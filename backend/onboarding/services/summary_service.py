"""
Interview Summary Service.

Generates a human-readable summary after interview completion,
shown to the interviewee as a recap of what was captured.
"""

import logging
import os
from typing import Dict, List, Optional
from uuid import UUID

from anthropic import AsyncAnthropic
from sqlalchemy.ext.asyncio import AsyncSession

from db.repositories.onboarding_repository import OnboardingRepository

logger = logging.getLogger(__name__)

SUMMARY_MODEL = os.getenv("INTERVIEW_MODEL", "claude-sonnet-4-6")


class InterviewSummaryService:
    """Generates interview summaries for completed sessions."""

    def __init__(self, db_session: AsyncSession):
        self.db_session = db_session
        self.repository = OnboardingRepository(db_session)
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY environment variable is required")
        self.client = AsyncAnthropic(api_key=api_key)

    async def generate_summary(
        self,
        session_id: UUID,
        interviewer_name: Optional[str] = None,
        review_summaries: Optional[List[Dict]] = None,
    ) -> str:
        """
        Generate a human-readable summary of the completed interview.

        Args:
            session_id: The interview session ID
            interviewer_name: Optional name of the interviewer entity (company context)
            review_summaries: Optional confirmed review summaries (used as source of
                truth instead of raw transcript when provided)

        Returns:
            Summary text (also stored on session.summary)
        """
        logger.info(f"Generating summary for session {session_id}")

        # Load session for rubric/topic info
        session = await self.repository.get_session_by_id(session_id)
        rubric = (session.interview_rubric or {}) if session else {}
        topic_names = [t.get("name", f"Topic {i+1}") for i, t in enumerate(rubric.get("topics", []))]
        topics_hint = "\n".join(f"- {name}" for name in topic_names) if topic_names else ""

        context = f" about {interviewer_name}" if interviewer_name else ""

        if review_summaries:
            # Build content from confirmed review summaries (Fix #1)
            content = self._build_content_from_review_summaries(review_summaries)
        else:
            # Fallback: build from raw transcript (backward compat)
            content = await self._build_content_from_transcript(session_id)

        if not content:
            summary = "Thank you for completing the interview! We'll use this information to set up your Hobbes agent."
            await self.repository.update_session(session_id, summary=summary)
            await self.db_session.commit()
            return summary

        prompt = f"""Based on this interview{context}, generate a structured summary in markdown for the person who was interviewed.

Format the summary as:
1. A brief thank-you opening line (1 sentence)
2. A "## Key Takeaways" section with the most important insights as bullet points
3. One section per interview topic using ### headings, with 1-2 bullet points summarizing what was captured for that topic. Skip topics with no meaningful content.
4. A brief closing "## Next Steps" section (1-2 sentences about what happens next — their Hobbes agent will be configured based on this conversation)

{"Interview topics covered:" + chr(10) + topics_hint if topics_hint else ""}

Be warm, professional, and concise. Use **bold** for key terms. Keep each section tight — no filler.

{content}"""

        try:
            response = await self.client.messages.create(
                model=SUMMARY_MODEL,
                max_tokens=1500,
                messages=[{"role": "user", "content": prompt}],
                system="You are Hobbes, a friendly AI that helps companies set up their Hobbes agents. Generate a brief, warm summary of the completed interview."
            )

            summary = response.content[0].text

        except Exception as e:
            logger.error(f"Failed to generate summary via LLM: {e}")
            summary = "Thank you for completing the interview! We've captured valuable information about your product and company. We'll use this to configure your Hobbes agent."

        # Store on session
        await self.repository.update_session(session_id, summary=summary)
        await self.db_session.commit()

        logger.info(f"Summary generated for session {session_id}")
        return summary

    def _build_content_from_review_summaries(self, review_summaries: List[Dict]) -> str:
        """Build LLM input from confirmed/edited review summaries."""
        sections = []
        for s in review_summaries:
            text = s.get("edited_summary") or s.get("summary", "")
            if not text or "wasn't covered" in text.lower():
                continue
            sections.append(f"### {s.get('topic_name', 'Topic')}\n{text}")

        if not sections:
            return ""

        return "Confirmed interview content by topic:\n---\n" + "\n\n".join(sections) + "\n---"

    async def _build_content_from_transcript(self, session_id: UUID) -> str:
        """Build LLM input from raw transcript entries (backward compat)."""
        entries = await self.repository.get_entries_by_session(session_id)
        if not entries:
            return ""

        transcript_lines = []
        for entry in entries:
            speaker = "Hobbes" if entry.speaker == "interviewer" else "You"
            transcript_lines.append(f"{speaker}: {entry.content}")
        transcript = "\n".join(transcript_lines)

        return f"Interview transcript:\n---\n{transcript[:8000]}\n---"
