"""
Trace Quality Agent.

Lightweight quality-tagging agent using Gemini with Pydantic structured output.
Analyzes sales conversation transcripts to assign a quality tier (golden/silver/bronze)
based on engagement depth, feature exploration, prospect context, and buying intent.

Used to tag Langfuse traces with quality tiers before upload,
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

# Default model for quality assessment
DEFAULT_MODEL = "gemini-3.1-pro-preview"


class TraceQualityResult(BaseModel):
    """Structured output from the trace quality agent."""

    quality_tier: Literal["golden", "silver", "bronze"] = Field(
        description="Quality tier of the conversation"
    )
    quality_reason: str = Field(
        description="1-2 sentence explanation of the quality assessment"
    )
    engagement_depth: Literal["deep", "moderate", "shallow"] = Field(
        description="How deeply the prospect engaged in the conversation"
    )
    feature_exploration_count: int = Field(
        ge=0,
        description="Number of distinct features or topics explored during the conversation"
    )
    has_prospect_context: bool = Field(
        description="Whether the prospect shared meaningful context (role, company, use case)"
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence score for the quality assessment (0.0-1.0)"
    )


_QUALITY_PROMPT = """\
You are a conversation quality analyst for an AI-powered product demo platform. \
Analyze this sales conversation between a prospect and an AI sales agent and \
assign a quality tier based on how rich and informative the conversation is.

**Quality Criteria:**

| Signal | Golden | Silver | Bronze |
|---|---|---|---|
| **Duration** | >= 3 min | 1-3 min | < 1 min |
| **Conversation turns** | >= 8 | 4-7 | < 4 |
| **Engagement depth** | Deep Q&A, objections handled | Moderate dialogue | Agent monologue / silence |
| **Feature exploration** | 3+ features/topics | 1-2 features | None |
| **Prospect context shared** | Role, company, use case | Partial info | None |
| **Buying intent** | High | Medium | Low |

A conversation is **golden** when the prospect is highly engaged — asking deep \
questions, raising objections, exploring multiple features, and sharing context \
about their role, company, and use case. The conversation feels like a real \
discovery call.

A conversation is **silver** when there is moderate engagement — some questions \
asked, 1-2 features explored, partial context shared. The prospect is interested \
but the conversation doesn't reach full depth.

A conversation is **bronze** when the conversation is shallow — very brief, \
few turns, the agent does most of the talking, no features explored, no prospect \
context shared. This includes test calls, accidental connections, or prospects \
who leave quickly.

Evaluate holistically — a short but highly focused conversation can still be \
silver if it covers meaningful ground. A long but shallow conversation should \
still be bronze.

**Conversation Transcript:**
{transcript}

**Call Metadata:**
- Duration: {duration_seconds:.0f} seconds ({duration_minutes:.1f} minutes)
- Conversation turns: {num_turns}

Analyze the conversation and provide your quality assessment.
"""


class TraceQualityAgent:
    """
    Lightweight agent that grades conversation quality from transcripts.

    Uses Gemini with Pydantic structured output to return a
    ``TraceQualityResult``.  On any failure the agent returns a
    fallback result with ``quality_tier="bronze"`` so that the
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
            logger.warning("Gemini API key not configured for trace quality agent")
            self.client = None
        else:
            try:
                self.client = genai.Client(api_key=self.api_key)
            except Exception as e:
                logger.error(f"Failed to initialize Gemini client for quality grading: {e}")
                self.client = None

    @staticmethod
    def _fallback_result(reason: str = "Quality could not be determined") -> TraceQualityResult:
        """Return a safe fallback result when quality grading cannot be performed."""
        return TraceQualityResult(
            quality_tier="bronze",
            quality_reason=reason,
            engagement_depth="shallow",
            feature_exploration_count=0,
            has_prospect_context=False,
            confidence=0.0,
        )

    @staticmethod
    def _parse_result(result) -> Optional[TraceQualityResult]:
        """Parse Gemini structured output, preferring parsed schema objects."""
        parsed = getattr(result, "parsed", None)
        if isinstance(parsed, TraceQualityResult):
            return parsed
        if isinstance(parsed, dict):
            return TraceQualityResult.model_validate(parsed)

        text = getattr(result, "text", None)
        if text:
            return TraceQualityResult.model_validate_json(text)

        return None

    async def grade(
        self,
        transcript: str,
        duration_seconds: float,
        num_turns: int,
    ) -> TraceQualityResult:
        """
        Grade a conversation's quality from the transcript.

        Args:
            transcript: Full conversation transcript text.
            duration_seconds: Call duration in seconds.
            num_turns: Number of conversation turns.

        Returns:
            ``TraceQualityResult`` with quality tier and metadata.
            On failure, returns a fallback result with tier ``"bronze"``.
        """
        if not self.client:
            logger.warning("No Gemini client available — returning bronze quality tier")
            return self._fallback_result("No AI client available")

        if not transcript or not transcript.strip():
            return self._fallback_result("Empty transcript")

        prompt = _QUALITY_PROMPT.format(
            transcript=transcript,
            duration_seconds=duration_seconds,
            duration_minutes=duration_seconds / 60.0,
            num_turns=num_turns,
        )

        response_config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=TraceQualityResult,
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
                    logger.warning("Empty response from Gemini for trace quality grading")
                    return self._fallback_result("Empty AI response")

                quality = self._parse_result(result)
                if quality is None:
                    logger.warning("Empty response from Gemini for trace quality grading")
                    return self._fallback_result("Empty AI response")

                logger.info(
                    f"Trace quality result: {quality.quality_tier} "
                    f"(engagement={quality.engagement_depth}, "
                    f"features={quality.feature_exploration_count}, "
                    f"confidence={quality.confidence:.2f})"
                )
                return quality
            except Exception as e:
                last_error = e
                if attempt < attempts - 1 and should_retry_structured_output(e):
                    logger.warning(
                        "Trace quality returned invalid structured JSON, retrying once: %s",
                        e,
                    )
                    await asyncio.sleep(STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS)
                    continue
                break

        logger.warning(f"Trace quality grading failed: {last_error}")
        return self._fallback_result(f"Quality grading error: {str(last_error)[:100]}")
