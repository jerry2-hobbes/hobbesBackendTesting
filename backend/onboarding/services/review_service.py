"""
Review Service for the Interview Review & Verify step.

Generates per-topic narrative summaries for user review,
handles inline edits with confidence updates, and manages
confirmation flow to completion.
"""

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Dict, List, Optional
from uuid import UUID

import anthropic
from anthropic import AsyncAnthropic
from sqlalchemy.ext.asyncio import AsyncSession

from db.repositories.onboarding_repository import OnboardingRepository
from db.models.onboarding_interviewer_session import OnboardingInterviewerSession
from .interview_engine import AdaptiveInterviewEngine
from .interview_planner_service import INTERVIEW_TOPICS
from .knowledge_profile_service import KnowledgeProfileService

logger = logging.getLogger(__name__)

REVIEW_MODEL = os.getenv("INTERVIEW_MODEL", "claude-sonnet-4-6")
_REVIEW_LLM_SEMAPHORE = asyncio.Semaphore(3)  # cap parallel per-topic LLM calls
REVIEW_TRANSCRIPT_CHUNK_CHARS = 4000


class ReviewService:
    """Handles the Review & Verify step between interview and completion."""

    def __init__(self, db_session: AsyncSession):
        self.db_session = db_session
        self.repository = OnboardingRepository(db_session)
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY environment variable is required")
        self.client = AsyncAnthropic(api_key=api_key)

    async def generate_review_summaries(self, session_id: UUID) -> Dict:
        """
        Generate per-topic narrative summaries for the review step.

        Uses parallel per-topic LLM calls for speed. Preserves prior
        edits for topics with no new conversation data.
        """
        session = await self.repository.get_session_by_id(
            session_id, include_entries=True, include_interviewer=True
        )
        if not session:
            raise ValueError(f"Session {session_id} not found")

        entries = await self.repository.get_entries_by_session(session_id)
        rubric = session.interview_rubric or {}
        topics = rubric.get("topics", [])
        field_confidence = session.field_confidence or {}

        # Group entries by topic_id
        entries_by_topic: Dict[str, list] = {}
        for entry in entries:
            if entry.topic_id:
                entries_by_topic.setdefault(entry.topic_id, []).append(entry)

        # Build prior edits map for preservation (Fix #3)
        prior_edits: Dict[str, dict] = {}
        if session.review_summaries:
            for s in session.review_summaries:
                if s.get("edited_summary"):
                    prior_edits[s["topic_id"]] = s

        now = datetime.now(timezone.utc).isoformat()
        summaries = []
        topics_needing_generation = []

        for topic in topics:
            topic_id = topic.get("id", "")
            topic_name = topic.get("name", "Unknown Topic")
            topic_entries = entries_by_topic.get(topic_id, [])

            # Check if this topic has a prior edit that should be preserved
            prior = prior_edits.get(topic_id)
            if prior and topic_entries:
                # Check if any entries are newer than the prior summary
                prior_generated_at = prior.get("generated_at", "")
                has_new_entries = any(
                    entry.created_at and entry.created_at.isoformat() > prior_generated_at
                    for entry in topic_entries
                    if entry.question_type != "review_edit"
                )
                if not has_new_entries:
                    # Preserve the prior edit -- no new conversation data
                    topic_conf = self._get_topic_confidence(topic, field_confidence)
                    summaries.append({
                        "topic_id": topic_id,
                        "topic_name": topic_name,
                        "summary": prior["summary"],
                        "edited_summary": prior["edited_summary"],
                        "confirmed": False,
                        "confidence_level": topic_conf,
                        "generated_at": prior["generated_at"],
                    })
                    continue

            if not topic_entries:
                # Skip untouched topics. Review should only show what this session actually covered.
                continue

            # Queue for LLM generation
            topics_needing_generation.append({
                "topic": topic,
                "entries": topic_entries,
                "index": len(summaries),  # placeholder position
            })
            summaries.append(None)  # placeholder

        # Parallel per-topic LLM calls with concurrency cap (Fix #5 + Arjun #6)
        if topics_needing_generation:
            tasks = [
                self._bounded_generate_topic_summary(
                    item["topic"], item["entries"], field_confidence, session
                )
                for item in topics_needing_generation
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for item, result in zip(topics_needing_generation, results):
                if isinstance(result, Exception):
                    logger.error(f"Failed to generate summary for topic {item['topic'].get('id')}: {result}")
                    result = {
                        "summary": f"We discussed {item['topic'].get('name', 'this topic')} during the conversation.",
                        "confidence_level": self._get_topic_confidence(item["topic"], field_confidence),
                    }

                topic = item["topic"]
                summaries[item["index"]] = {
                    "topic_id": topic.get("id", ""),
                    "topic_name": topic.get("name", "Unknown Topic"),
                    "summary": result["summary"],
                    "edited_summary": None,
                    "confirmed": False,
                    "confidence_level": result["confidence_level"],
                    "generated_at": now,
                }

        # Remove any remaining None placeholders (shouldn't happen)
        summaries = [s for s in summaries if s is not None]

        # Store and transition phase
        await self.repository.update_session(
            session_id, review_summaries=summaries
        )
        await self.repository.update_session(session_id, phase="reviewing")
        await self.db_session.commit()

        # Compute topic confidence
        topic_confidence = AdaptiveInterviewEngine.compute_topic_confidence(rubric, field_confidence)
        overall = AdaptiveInterviewEngine.compute_overall_confidence(rubric, field_confidence)

        return {
            "session_id": str(session_id),
            "topic_summaries": summaries,
            "overall_confidence": round(overall, 3),
            "topic_confidence": topic_confidence,
        }

    async def process_review_edit(
        self, session_id: UUID, topic_id: str, edited_summary: str
    ) -> Dict:
        """
        Process a user edit to a topic summary.

        No LLM re-analysis (Fix #2). User edits are a stronger signal
        than LLM-estimated confidence, so we directly boost confidence.
        """
        session = await self.repository.get_session_by_id(session_id, for_update=True)
        if not session:
            raise ValueError(f"Session {session_id} not found")

        review_summaries = session.review_summaries or []
        rubric = session.interview_rubric or {}
        field_confidence = dict(session.field_confidence or {})

        # Find and update the topic in review_summaries
        topic_found = False
        for summary in review_summaries:
            if summary["topic_id"] == topic_id:
                summary["edited_summary"] = edited_summary
                topic_found = True
                break

        if not topic_found:
            raise ValueError(f"Topic {topic_id} not found in review summaries")

        # Create audit trail entry
        await self.repository.create_entry(
            session_id=session_id,
            speaker="user",
            content=edited_summary,
            topic_id=topic_id,
            question_type="review_edit",
        )

        # Build a lookup of canonical INTERVIEW_TOPICS by id for fallback
        canonical_topic_lookup = {
            str(t.get("id")): t
            for t in INTERVIEW_TOPICS
            if t.get("id")
        }

        # Direct confidence boost (Fix #2): user explicitly corrected this info
        matched_fields = []
        for topic in rubric.get("topics", []):
            if topic.get("id") == topic_id:
                matched_fields = topic.get("target_fields", [])
                break

        # If the rubric topic has empty target_fields, look up from canonical definitions
        if not matched_fields:
            canonical = canonical_topic_lookup.get(topic_id)
            if canonical:
                matched_fields = canonical.get("target_fields", [])

        for field in matched_fields:
            current = field_confidence.get(field, 0.0)
            field_confidence[field] = max(current, 0.85)

        # Save updates
        await self.repository.update_session(
            session_id,
            review_summaries=review_summaries,
            field_confidence=field_confidence,
        )
        await self.db_session.commit()

        # Recompute topic confidence
        topic_confidence = AdaptiveInterviewEngine.compute_topic_confidence(
            rubric, field_confidence
        )

        return {
            "session_id": str(session_id),
            "topic_id": topic_id,
            "topic_confidence": topic_confidence,
        }

    async def confirm_review(self, session_id: UUID) -> Dict:
        """
        Confirm all review summaries and complete the interview.

        Boosts confirmed topic confidence (Fix #1) and generates
        the final summary from review summaries, not raw transcript.
        """
        session = await self.repository.get_session_by_id(
            session_id, include_interviewer=True
        )
        if not session:
            raise ValueError(f"Session {session_id} not found")

        review_summaries = session.review_summaries or []
        rubric = session.interview_rubric or {}
        field_confidence = dict(session.field_confidence or {})

        # Build a lookup of canonical INTERVIEW_TOPICS by id for fallback
        canonical_topic_lookup = {
            str(t.get("id")): t
            for t in INTERVIEW_TOPICS
            if t.get("id")
        }

        # Mark all topics as confirmed + boost confidence
        for summary in review_summaries:
            summary["confirmed"] = True

            # Boost confirmed fields to 0.9
            topic_id = summary["topic_id"]
            matched_fields = []
            for topic in rubric.get("topics", []):
                if topic.get("id") == topic_id:
                    matched_fields = topic.get("target_fields", [])
                    break

            # If the rubric topic has empty target_fields, look up from canonical definitions
            if not matched_fields:
                canonical = canonical_topic_lookup.get(topic_id)
                if canonical:
                    matched_fields = canonical.get("target_fields", [])

            for field in matched_fields:
                current = field_confidence.get(field, 0.0)
                field_confidence[field] = max(current, 0.9)

        # Save confidence and summaries
        await self.repository.update_session(
            session_id,
            review_summaries=review_summaries,
            field_confidence=field_confidence,
        )

        # Transition to completed
        await self.repository.update_session_phase(session_id, "completed")

        # Compose summary directly from confirmed review summaries (no LLM)
        interviewer_name = session.interviewer.name if session.interviewer else None
        context = f" about {interviewer_name}" if interviewer_name else ""
        summary = self._compose_summary_from_reviews(review_summaries, context)

        # Store on session
        await self.repository.update_session(session_id, summary=summary)
        profile_service = KnowledgeProfileService(self.db_session)
        await profile_service.merge_session_into_profile(
            session_id,
            merge_reason="review_confirmed",
        )

        # Centralized completion hook: mark any knowledge gaps linked to this
        # session as resolved with training-session attribution. Best-effort
        # + idempotent — see ``gap_resolution_hook`` for guarantees. Runs
        # before the commit below so the gap-resolution writes ride the same
        # transaction as the rest of session completion.
        from .gap_resolution_hook import resolve_linked_gaps_for_session
        await resolve_linked_gaps_for_session(session, self.db_session)

        await self.db_session.commit()

        # Gap-resolution sessions auto-trigger live-prompt regeneration so
        # the new knowledge reaches the production agent without requiring a
        # separate manual regen step. Regular Open Questions / Continue
        # Training sessions retain the existing behavior (prompt marked
        # stale, manual regen). Runs after commit so the trigger reads the
        # already-persisted prompt_status='stale' written by the merge.
        # Best-effort: failures stay scoped here and don't affect the
        # already-committed gap-resolution outcome.
        if session.resolving_gap_summary_ids and session.interviewer_id:
            from .gap_resolution_hook import trigger_prompt_regeneration_for_session
            await trigger_prompt_regeneration_for_session(
                db_session=self.db_session,
                interviewer_id=session.interviewer_id,
                organization_id=session.organization_id,
                acting_user_id=session.created_by_user_id,
                resolving_gap_summary_ids=session.resolving_gap_summary_ids,
            )
            # start_generation_job writes prompt_status='regenerating' on
            # the interviewer but does not commit (mirrors the router-driven
            # flow which commits after). Commit here so the in-flight regen
            # state is durable.
            await self.db_session.commit()

        # Compute overall confidence
        overall = AdaptiveInterviewEngine.compute_overall_confidence(rubric, field_confidence)

        return {
            "session_id": str(session_id),
            "summary": summary,
            "overall_confidence": round(overall, 3),
        }

    # ========================================
    # PRIVATE HELPERS
    # ========================================

    def _get_topic_confidence(self, topic: dict, field_confidence: dict) -> float:
        """Compute average confidence for a single topic."""
        fields = topic.get("target_fields", [])
        if not fields:
            # Empty target_fields means we can't compute field-based confidence.
            # Return a reasonable default rather than 0 which is misleading.
            return 0.5
        scores = [field_confidence.get(f, 0.0) for f in fields]
        return round(sum(scores) / len(scores), 3)

    async def _bounded_generate_topic_summary(
        self, topic: dict, entries: list, field_confidence: dict, session: OnboardingInterviewerSession
    ) -> dict:
        """Semaphore-bounded wrapper to cap parallel LLM calls."""
        async with _REVIEW_LLM_SEMAPHORE:
            return await self._generate_topic_summary(topic, entries, field_confidence, session)

    def _compose_summary_from_reviews(
        self, review_summaries: List[Dict], context: str = ""
    ) -> str:
        """Compose final summary directly from confirmed review summaries."""
        lines = [f"Thank you for completing this interview{context}! Here's a summary of what we captured.\n"]

        for s in review_summaries:
            text = s.get("edited_summary") or s.get("summary", "")
            if not text or "wasn't covered" in text.lower():
                continue
            topic_name = s.get("topic_name", "Topic")
            lines.append(f"### {topic_name}\n{text}\n")

        lines.append("---\n\nWe'll use this to configure your Hobbes agent — you'll be able to review and refine everything before it goes live.")
        return "\n".join(lines)

    async def _generate_topic_summary(
        self,
        topic: dict,
        entries: list,
        field_confidence: dict,
        session: OnboardingInterviewerSession,
    ) -> dict:
        """Generate a narrative summary for a single topic via LLM."""
        topic_name = topic.get("name", "Unknown Topic")
        topic_description = topic.get("description", "")
        target_fields = topic.get("target_fields", [])

        # Build transcript for this topic
        transcript_lines = []
        for entry in entries:
            if entry.question_type == "review_edit":
                continue  # Skip prior review edits from transcript
            speaker = "Hobbes" if entry.speaker == "interviewer" else "You"
            transcript_lines.append(f"{speaker}: {entry.content}")
        transcript = "\n".join(transcript_lines)

        # Confidence context
        field_scores = {f: field_confidence.get(f, 0.0) for f in target_fields}
        avg_confidence = self._get_topic_confidence(topic, field_confidence)

        # Company context
        company_name = ""
        if session.interviewer:
            profile_payload = (
                session.interviewer.knowledge_profile.knowledge_profile
                if getattr(session.interviewer, "knowledge_profile", None) else {}
            ) or {}
            facets = profile_payload.get("resolved_facets") or session.interviewer.facets or {}
            company_name = (
                facets.get("product", {}).get("name")
                or facets.get("company_name", "")
            )

        try:
            summary_text = await self._summarize_topic_transcript(
                topic_name=topic_name,
                topic_description=topic_description,
                company_name=company_name,
                transcript=transcript,
            )
        except Exception as e:
            logger.error(f"LLM summary generation failed for topic {topic_name}: {e}")
            summary_text = f"We discussed {topic_name} during the conversation."

        return {
            "summary": summary_text,
            "confidence_level": avg_confidence,
        }

    async def _summarize_topic_transcript(
        self,
        *,
        topic_name: str,
        topic_description: str,
        company_name: str,
        transcript: str,
    ) -> str:
        """Summarize full topic transcript without blind prefix truncation."""
        if len(transcript) <= REVIEW_TRANSCRIPT_CHUNK_CHARS:
            return await self._summarize_topic_chunk(
                topic_name=topic_name,
                topic_description=topic_description,
                company_name=company_name,
                transcript=transcript,
                chunk_label=None,
            )

        chunks = [
            transcript[i:i + REVIEW_TRANSCRIPT_CHUNK_CHARS]
            for i in range(0, len(transcript), REVIEW_TRANSCRIPT_CHUNK_CHARS)
        ]
        chunk_summaries = []
        for index, chunk in enumerate(chunks, start=1):
            chunk_summary = await self._summarize_topic_chunk(
                topic_name=topic_name,
                topic_description=topic_description,
                company_name=company_name,
                transcript=chunk,
                chunk_label=f"chunk {index} of {len(chunks)}",
            )
            chunk_summaries.append(f"Chunk {index}: {chunk_summary}")

        synthesis_prompt = f"""Combine these chunk summaries into one concise narrative summary in second person.

Topic: {topic_name}
{f'Description: {topic_description}' if topic_description else ''}
{f'Company: {company_name}' if company_name else ''}

The original conversation was long and was summarized in ordered chunks. The chunks cover the full stored transcript for this topic.

The final summary should:
- Be written in second person ("You described...", "Your product...")
- Be 2-4 sentences capturing the key information shared across all chunks
- Be factual and specific
- Avoid saying the conversation was cut off, truncated, or incomplete unless the speaker explicitly said that

Chunk summaries:
---
{chr(10).join(chunk_summaries)}
---

Write ONLY the narrative summary, nothing else."""

        return await self._call_summary_model(
            prompt=synthesis_prompt,
            system="You are summarizing a complete interview topic from ordered chunk summaries. Be accurate, concise, and do not infer missing content from chunk boundaries.",
        )

    async def _summarize_topic_chunk(
        self,
        *,
        topic_name: str,
        topic_description: str,
        company_name: str,
        transcript: str,
        chunk_label: Optional[str],
    ) -> str:
        chunk_context = (
            f"\nThis is {chunk_label} of a longer stored transcript. Summarize only the information present here; do not say the conversation was cut off because this is an intentional chunk."
            if chunk_label else ""
        )
        prompt = f"""Based on this interview conversation about "{topic_name}", generate a concise narrative summary in second person.

Topic: {topic_name}
{f'Description: {topic_description}' if topic_description else ''}
{f'Company: {company_name}' if company_name else ''}
{chunk_context}

The summary should:
- Be written in second person ("You described...", "Your product...")
- Be 2-4 sentences capturing the key information shared
- Be factual and specific, using details from the conversation
- Note any areas that seem incomplete or unclear
- Avoid saying the conversation was cut off, truncated, or incomplete unless the speaker explicitly said that

Conversation:
---
{transcript}
---

Write ONLY the narrative summary, nothing else."""

        return await self._call_summary_model(
            prompt=prompt,
            system="You are summarizing an interview conversation for the person who was interviewed. Be accurate, concise, and use second person.",
        )

    async def _call_summary_model(self, *, prompt: str, system: str) -> str:
        for attempt in range(3):
            try:
                response = await self.client.messages.create(
                    model=REVIEW_MODEL,
                    max_tokens=500,
                    messages=[{"role": "user", "content": prompt}],
                    system=system,
                )
                return response.content[0].text.strip()
            except anthropic.RateLimitError:
                if attempt < 2:
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise
        raise RuntimeError("Summary generation failed after retries")
