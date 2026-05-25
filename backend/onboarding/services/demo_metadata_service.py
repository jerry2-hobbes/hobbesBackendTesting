"""
Demo Metadata Enrichment Service.

Enriches Content Library video segment metadata with product knowledge
from the onboarding interview. Called during config generation as a
best-effort step after config is applied to SalesAgent.

Updates ai_context and tags on each segment to make the sales agent's
demo conversations more product-aware.
"""

import json
import logging
import os
import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

import google.genai as genai
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from db.models.onboarding_interviewer import OnboardingInterviewer
from db.models.onboarding_interviewer_session import OnboardingInterviewerSession
from db.models.onboarding_interviewer_entry import OnboardingInterviewerEntry
from db.models.organization_video import OrganizationVideo
from db.repositories.video_segment_repository import VideoSegmentRepository

logger = logging.getLogger(__name__)

MAX_SEGMENTS_PER_CALL = 30
MAX_TRANSCRIPT_PER_SEGMENT = 300
MAX_USER_RESPONSES = 20
MAX_USER_RESPONSE_CHARS = 300
MAX_SUMMARY_CHARS = 2000
GEMINI_MODEL = "gemini-3.1-pro-preview"


class DemoMetadataEnrichmentService:
    """Enriches Content Library video segment metadata with interview product knowledge."""

    def __init__(self, db_session: AsyncSession):
        self.db_session = db_session
        self.api_key = os.getenv("GEMINI_API_KEY")

    async def enrich_from_interview(
        self,
        interviewer_id: UUID,
        organization_id: UUID,
    ) -> Dict[str, Any]:
        """
        Main entry point. Enriches video segment metadata using interview data.

        Returns dict with status and counts.
        """
        # Load interviewer
        stmt = (
            select(OnboardingInterviewer)
            .options(joinedload(OnboardingInterviewer.knowledge_profile))
            .where(OnboardingInterviewer.id == interviewer_id)
        )
        interviewer = (await self.db_session.execute(stmt)).scalar_one_or_none()
        if not interviewer:
            return {"status": "skipped", "reason": "interviewer_not_found"}

        video_ids = interviewer.selected_video_ids or []
        if not video_ids:
            return {"status": "skipped", "reason": "no_videos_selected"}

        valid_video_ids = await self._filter_owned_video_ids(video_ids, organization_id)
        if not valid_video_ids:
            return {"status": "skipped", "reason": "no_owned_videos_selected"}

        if not self.api_key:
            return {"status": "skipped", "reason": "gemini_api_key_not_configured"}

        # Load latest session
        session_stmt = (
            select(OnboardingInterviewerSession)
            .where(OnboardingInterviewerSession.interviewer_id == interviewer.id)
            .order_by(
                OnboardingInterviewerSession.updated_at.desc(),
                OnboardingInterviewerSession.created_at.desc(),
            )
            .limit(1)
        )
        latest_session = (await self.db_session.execute(session_stmt)).scalar_one_or_none()

        # Load transcript entries if session exists
        entries: List[OnboardingInterviewerEntry] = []
        if latest_session:
            entry_stmt = (
                select(OnboardingInterviewerEntry)
                .where(OnboardingInterviewerEntry.session_id == latest_session.id)
                .order_by(OnboardingInterviewerEntry.sequence_number.desc())
                .limit(MAX_USER_RESPONSES * 2)  # Fetch enough to get ~20 user responses
            )
            entries = list((await self.db_session.execute(entry_stmt)).scalars().all())
            entries.reverse()

        # Build product context
        product_context = self._build_product_context(interviewer, latest_session, entries)
        if not product_context.strip():
            return {"status": "skipped", "reason": "no_product_context"}

        # Enrich each video
        total_enriched = 0
        videos_processed = 0
        for vid_id in valid_video_ids:
            try:
                result = await self._enrich_video_segments(vid_id, product_context, interviewer_id)
                total_enriched += result.get("segments_updated", 0)
                videos_processed += 1
            except Exception as e:
                logger.error(f"Failed to enrich video {vid_id}: {e}", exc_info=True)

        return {
            "status": "completed",
            "videos_processed": videos_processed,
            "segments_enriched": total_enriched,
        }

    async def _filter_owned_video_ids(
        self,
        video_ids: List[Any],
        organization_id: UUID,
    ) -> List[UUID]:
        """Keep only selected video IDs that belong to the organization."""
        parsed_ids: List[UUID] = []
        for value in video_ids:
            try:
                parsed_ids.append(UUID(str(value)))
            except (TypeError, ValueError):
                logger.warning("Skipping invalid selected video id: %s", value)

        if not parsed_ids:
            return []

        unique_ids: List[UUID] = []
        seen = set()
        for video_id in parsed_ids:
            if video_id in seen:
                continue
            seen.add(video_id)
            unique_ids.append(video_id)

        stmt = (
            select(OrganizationVideo.id)
            .where(
                OrganizationVideo.organization_id == organization_id,
                OrganizationVideo.id.in_(unique_ids),
            )
        )
        result = await self.db_session.execute(stmt)
        owned_ids = {row[0] for row in result.all()}

        filtered = [video_id for video_id in unique_ids if video_id in owned_ids]
        dropped = [str(video_id) for video_id in unique_ids if video_id not in owned_ids]
        if dropped:
            logger.warning(
                "Skipping selected videos not owned by organization %s: %s",
                organization_id,
                ", ".join(dropped),
            )
        return filtered

    def _build_product_context(
        self,
        interviewer: OnboardingInterviewer,
        session: Optional[OnboardingInterviewerSession],
        entries: List[OnboardingInterviewerEntry],
    ) -> str:
        """Build structured product context from all interview data."""
        sections = []

        # Facets
        profile_payload = (
            interviewer.knowledge_profile.knowledge_profile
            if getattr(interviewer, "knowledge_profile", None) else {}
        ) or {}
        facets = profile_payload.get("resolved_facets") or interviewer.facets or {}
        if facets:
            # Extract key facets (matching config generator's pattern)
            subset = {}
            for key in ("product", "target_audience", "messaging", "pricing"):
                if key in facets:
                    subset[key] = facets[key]
            for key in ("features", "value_propositions", "use_cases"):
                if key in facets and isinstance(facets[key], list):
                    subset[key] = facets[key][:8]
            if subset:
                sections.append(
                    "## Product Facets\n" + json.dumps(subset, indent=2, ensure_ascii=False)
                )

        # Interview summary
        if session and session.summary:
            summary = str(session.summary)[:MAX_SUMMARY_CHARS]
            sections.append(f"## Interview Summary\n{summary}")

        confirmed_topics = profile_payload.get("confirmed_topic_summaries", {})
        if isinstance(confirmed_topics, dict) and confirmed_topics:
            topic_lines = []
            for payload in list(confirmed_topics.values())[:6]:
                if not isinstance(payload, dict):
                    continue
                topic_name = payload.get("topic_name", "Topic")
                topic_summary = (payload.get("summary") or "").strip()
                if topic_summary:
                    topic_lines.append(f"- {topic_name}: {topic_summary[:280]}")
            if topic_lines:
                sections.append("## Confirmed Topic Knowledge\n" + "\n".join(topic_lines))

        demo_strategy = profile_payload.get("demo_strategy", {})
        if isinstance(demo_strategy, dict):
            demo_lines = []
            if demo_strategy.get("demo_flow_summary"):
                demo_lines.append(f"- Flow: {demo_strategy['demo_flow_summary']}")
            if demo_strategy.get("product_capabilities"):
                demo_lines.append(
                    "- Capabilities: " + ", ".join(str(item) for item in demo_strategy["product_capabilities"][:6])
                )
            if demo_strategy.get("key_topics"):
                demo_lines.append(
                    "- Topics: " + ", ".join(str(item) for item in demo_strategy["key_topics"][:6])
                )
            if demo_lines:
                sections.append("## Demo Strategy\n" + "\n".join(demo_lines))

        # User responses (product knowledge from human)
        user_responses = []
        for entry in entries:
            if (entry.speaker or "").strip().lower() == "user" and entry.content:
                content = str(entry.content)[:MAX_USER_RESPONSE_CHARS]
                topic = f" [{entry.topic_id}]" if entry.topic_id else ""
                user_responses.append(f"- {content}{topic}")
                if len(user_responses) >= MAX_USER_RESPONSES:
                    break
        if user_responses:
            sections.append(
                "## Key Interview Responses\n" + "\n".join(user_responses)
            )

        # Field confidence (for weighting)
        if session and session.field_confidence:
            high_conf = {
                k: round(v, 2)
                for k, v in session.field_confidence.items()
                if isinstance(v, (int, float)) and v >= 0.7
            }
            if high_conf:
                sections.append(
                    "## High-Confidence Fields\n"
                    + json.dumps(high_conf, indent=2)
                )

        return "\n\n".join(sections)

    async def _enrich_video_segments(
        self,
        video_id: UUID,
        product_context: str,
        interviewer_id: UUID,
    ) -> Dict[str, Any]:
        """Enrich all segments of a single video using product context."""
        segment_repo = VideoSegmentRepository(self.db_session)
        segments = await segment_repo.get_all_for_video(video_id)

        if not segments:
            return {"segments_updated": 0}

        total_updated = 0

        # Batch segments to stay within prompt limits
        for i in range(0, len(segments), MAX_SEGMENTS_PER_CALL):
            batch = segments[i : i + MAX_SEGMENTS_PER_CALL]
            try:
                enrichments = await self._call_gemini_for_batch(product_context, batch)
                if not enrichments:
                    continue

                # Build lookup by segment_id
                enrichment_map = {}
                for item in enrichments:
                    sid = item.get("segment_id")
                    if sid:
                        enrichment_map[sid] = item

                # Apply enrichments
                batch_updates = 0
                for seg in batch:
                    seg_id_str = str(seg.id)
                    if seg_id_str not in enrichment_map:
                        continue

                    enrichment = enrichment_map[seg_id_str]
                    enriched_ai_context = enrichment.get("enriched_ai_context")
                    additional_tags = enrichment.get("additional_tags", [])

                    if not enriched_ai_context and not additional_tags:
                        continue

                    # Preserve originals for rollback
                    existing_metadata = dict(seg.custom_metadata or {})
                    if "interview_enrichment" not in existing_metadata:
                        # First enrichment — store originals
                        existing_metadata["interview_enrichment"] = {
                            "original_ai_context": seg.ai_context,
                            "original_tags": list(seg.tags or []),
                            "enriched_at": datetime.now(timezone.utc).isoformat(),
                            "interviewer_id": str(interviewer_id),
                        }
                    else:
                        # Re-enrichment — use stored originals as base, update timestamp
                        existing_metadata["interview_enrichment"]["enriched_at"] = (
                            datetime.now(timezone.utc).isoformat()
                        )
                        existing_metadata["interview_enrichment"]["interviewer_id"] = str(
                            interviewer_id
                        )

                    # Build updated fields
                    new_ai_context = enriched_ai_context or seg.ai_context
                    existing_tags = list(seg.tags or [])
                    new_tags = existing_tags + [
                        t for t in additional_tags if t not in existing_tags
                    ]

                    await segment_repo.update_segment(
                        seg.id,
                        ai_context=new_ai_context,
                        tags=new_tags,
                        custom_metadata=existing_metadata,
                        commit=False,
                    )
                    total_updated += 1
                    batch_updates += 1

                if batch_updates:
                    await self.db_session.commit()

            except Exception as e:
                logger.error(
                    f"Failed to enrich batch starting at index {i} for video {video_id}: {e}",
                    exc_info=True,
                )

        return {"segments_updated": total_updated}

    async def _call_gemini_for_batch(
        self,
        product_context: str,
        segments: list,
    ) -> Optional[List[Dict]]:
        """Call Gemini to produce enriched metadata for a batch of segments."""
        # Build per-segment blocks
        segment_blocks = []
        for idx, seg in enumerate(segments):
            block = f"### Segment {idx + 1} (id: {seg.id})"
            if seg.label:
                block += f"\n- Label: {seg.label}"
            if seg.ai_context:
                block += f"\n- Current AI Context: {seg.ai_context}"
            if seg.tags:
                block += f"\n- Current Tags: {json.dumps(seg.tags)}"
            if seg.speech_transcript:
                transcript = str(seg.speech_transcript)[:MAX_TRANSCRIPT_PER_SEGMENT]
                block += f"\n- Speech: {transcript}"
            if seg.description:
                block += f"\n- Description: {seg.description}"
            segment_blocks.append(block)

        segments_text = "\n\n".join(segment_blocks)

        prompt = (
            "You are enriching video demo segment metadata with product knowledge "
            "gathered from a customer interview.\n\n"
            f"{product_context}\n\n"
            "## Segments\n\n"
            f"{segments_text}\n\n"
            "## Instructions\n"
            "For each segment, produce:\n"
            "1. enriched_ai_context: Keep ALL original factual content from the current "
            "AI context. APPEND 1-2 sentences connecting the segment to specific product "
            "features, value propositions, or target audience needs from the product context. "
            "Include guidance on when an agent should show this segment.\n"
            "2. additional_tags: 2-5 new tags derived from product context. Do NOT repeat "
            "existing tags. Use lowercase, hyphenated format.\n\n"
            "Return a JSON array:\n"
            '[{"segment_id": "...", "enriched_ai_context": "...", "additional_tags": ["...", ...]}]\n'
            "JSON only, no markdown fences."
        )

        client = genai.Client(api_key=self.api_key)
        response = await asyncio.to_thread(
            client.models.generate_content,
            model=GEMINI_MODEL,
            contents=prompt,
        )

        raw_text = (response.text or "").strip()

        # Strip markdown fences if present
        if raw_text.startswith("```"):
            lines = raw_text.split("\n")
            # Remove first and last fence lines
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            raw_text = "\n".join(lines).strip()

        try:
            result = json.loads(raw_text)
            if isinstance(result, list):
                return result
            logger.warning("Gemini returned non-array JSON for enrichment")
            return None
        except (json.JSONDecodeError, ValueError) as e:
            logger.error(f"Failed to parse Gemini enrichment response: {e}")
            return None
