"""
Lead Qualification Agent.

Lightweight qualification agent using Gemini with Pydantic structured output.
Analyzes sales conversation transcripts to determine lead qualification status
using the BANT framework (Budget, Authority, Need, Timeline).

Used to tag Langfuse traces with qualification status before upload,
enabling server-side filtering in the prompt optimization pipeline.
"""

import asyncio
import logging
import os
from typing import Literal, Optional

from google import genai
from google.genai import types
from pydantic import BaseModel, Field
from voice_pipeline.services.evaluation.gemini_retry_utils import (
    STRUCTURED_OUTPUT_RETRY_ATTEMPTS,
    STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS,
    should_retry_structured_output,
)

logger = logging.getLogger(__name__)

# Default model for qualification assessment
DEFAULT_MODEL = "gemini-3.1-pro-preview"


class LeadQualificationResult(BaseModel):
    """Structured output from the lead qualification agent."""

    qualification_status: Literal["qualified", "unqualified", "unknown"] = Field(
        description="Overall qualification status of the lead"
    )
    qualification_reason: str = Field(
        description="1-2 sentence explanation of the qualification decision"
    )
    buying_intent: Literal["low", "medium", "high"] = Field(
        description="Assessed buying intent level"
    )
    has_expressed_need: bool = Field(
        description="Whether the prospect expressed a clear business need or pain point"
    )
    is_decision_maker: Optional[bool] = Field(
        default=None,
        description="Whether the prospect appears to be a decision maker, or None if unclear"
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence score for the qualification assessment (0.0-1.0)"
    )


_QUALIFICATION_PROMPT = """\
You are a lead qualification specialist for an AI-powered product demo platform. \
Analyze this sales conversation between a prospect and an AI sales agent and \
determine the prospect's qualification status.

**Qualification Criteria (BANT Framework):**

A lead is **qualified** when they demonstrate at least 2 of the following:
1. **Need**: They express a clear pain point, business challenge, or use case that \
the product can address
2. **Interest/Authority**: They ask substantive questions about features, pricing, \
implementation, or they indicate decision-making power or represent the buying team
3. **Timeline**: They mention a timeline, urgency, or upcoming initiative related \
to the product
4. **Engagement**: They actively participate with meaningful, multi-turn dialogue \
showing genuine interest (not just one-word answers)

A lead is **unqualified** when:
- They have no genuine business need (wrong industry, wrong use case, or no real \
problem to solve)
- They are clearly just browsing, testing, or exploring with no purchase intent
- They are a competitor, researcher, or student with no buying authority
- The conversation reveals a fundamental mismatch between their needs and the product
- They explicitly state they are not interested or not looking to buy

A lead is **unknown** when:
- The conversation is too brief or shallow to make a reliable determination \
(e.g., fewer than 3 meaningful exchanges)
- They showed some initial interest but didn't reveal enough about their needs, \
role, or authority
- The conversation ended abruptly before sufficient discovery could take place

**Conversation Transcript:**
{transcript}

**Call Metadata:**
- Duration: {duration_seconds:.0f} seconds ({duration_minutes:.1f} minutes)
- Conversation turns: {num_turns}

Analyze the conversation and provide your qualification assessment. Be decisive — \
only use "unknown" when there truly is not enough information to make a call. \
Focus on signals of genuine buying intent and product-need fit.
"""


class LeadQualificationAgent:
    """
    Lightweight agent that qualifies leads from conversation transcripts.

    Uses Gemini with Pydantic structured output to return a
    ``LeadQualificationResult``.  On any failure the agent returns a
    fallback result with ``qualification_status="unknown"`` so that the
    caller always gets a usable tag value.

    Args:
        api_key: Google AI API key. Falls back to GEMINI_API_KEY / GOOGLE_API_KEY env vars.
        model: Gemini model name. Defaults to ``gemini-3.1-pro-preview``.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = DEFAULT_MODEL,
    ):
        self.api_key = (
            api_key
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
        )
        self.model = model

        if not self.api_key:
            logger.warning("Gemini API key not configured for lead qualification agent")
            self.client = None
        else:
            try:
                self.client = genai.Client(api_key=self.api_key)
            except Exception as e:
                logger.error(f"Failed to initialize Gemini client for qualification: {e}")
                self.client = None

    @staticmethod
    def _fallback_result(reason: str = "Qualification could not be determined") -> LeadQualificationResult:
        """Return a safe fallback result when qualification cannot be performed."""
        return LeadQualificationResult(
            qualification_status="unknown",
            qualification_reason=reason,
            buying_intent="low",
            has_expressed_need=False,
            is_decision_maker=None,
            confidence=0.0,
        )

    @staticmethod
    def _parse_result(result) -> Optional[LeadQualificationResult]:
        """Parse Gemini structured output, preferring parsed schema objects."""
        parsed = getattr(result, "parsed", None)
        if isinstance(parsed, LeadQualificationResult):
            return parsed
        if isinstance(parsed, dict):
            return LeadQualificationResult.model_validate(parsed)

        text = getattr(result, "text", None)
        if text:
            return LeadQualificationResult.model_validate_json(text)

        return None

    async def qualify(
        self,
        transcript: str,
        duration_seconds: float,
        num_turns: int,
    ) -> LeadQualificationResult:
        """
        Qualify a lead from a conversation transcript.

        Args:
            transcript: Full conversation transcript text.
            duration_seconds: Call duration in seconds.
            num_turns: Number of conversation turns.

        Returns:
            ``LeadQualificationResult`` with qualification status and metadata.
            On failure, returns a fallback result with status ``"unknown"``.
        """
        if not self.client:
            logger.warning("No Gemini client available — returning unknown qualification")
            return self._fallback_result("No AI client available")

        if not transcript or not transcript.strip():
            return self._fallback_result("Empty transcript")

        prompt = _QUALIFICATION_PROMPT.format(
            transcript=transcript,
            duration_seconds=duration_seconds,
            duration_minutes=duration_seconds / 60.0,
            num_turns=num_turns,
        )

        response_config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=LeadQualificationResult,
        )

        attempts = STRUCTURED_OUTPUT_RETRY_ATTEMPTS + 1
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                result = await self.client.aio.models.generate_content(
                    model=self.model,
                    contents=prompt,
                    config=response_config,
                )

                if not result:
                    logger.warning("Empty response from Gemini for lead qualification")
                    return self._fallback_result("Empty AI response")

                qualification = self._parse_result(result)
                if qualification is None:
                    logger.warning("Empty response from Gemini for lead qualification")
                    return self._fallback_result("Empty AI response")

                logger.info(
                    f"Lead qualification result: {qualification.qualification_status} "
                    f"(intent={qualification.buying_intent}, confidence={qualification.confidence:.2f})"
                )
                return qualification
            except Exception as e:
                last_error = e
                if attempt < attempts - 1 and should_retry_structured_output(e):
                    logger.warning(
                        "Lead qualification returned invalid structured JSON, retrying once: %s",
                        e,
                    )
                    await asyncio.sleep(STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS)
                    continue
                break

        logger.warning(f"Lead qualification failed: {last_error}")
        return self._fallback_result(f"Qualification error: {str(last_error)[:100]}")
