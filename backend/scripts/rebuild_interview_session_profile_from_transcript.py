"""Rebuild a completed interview session merge from raw transcript evidence.

Dry-run by default. Use ``--apply`` only after reviewing the proposed patch.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from types import SimpleNamespace
from uuid import UUID

from db.postgres.postgres_session import get_postgres_session
from onboarding.services.knowledge_profile_service import KnowledgeProfileService


async def _build_repair_patch(service, session, profile, *, apply: bool):
    return await service._build_profile_patch(
        session,
        profile=profile,
        merge_reason="transcript_repair" if apply else "transcript_repair_dry_run",
    )


def _snapshot_interviewer_for_patch(interviewer):
    if not interviewer:
        return None
    return SimpleNamespace(
        id=interviewer.id,
        organization_id=interviewer.organization_id,
        created_by_user_id=interviewer.created_by_user_id,
        facets=interviewer.facets,
        synthesis=interviewer.synthesis,
        interview_rubric=interviewer.interview_rubric,
        last_prompt_profile_version=interviewer.last_prompt_profile_version,
    )


def _snapshot_session_for_patch(session):
    interviewer = _snapshot_interviewer_for_patch(session.interviewer)
    return SimpleNamespace(
        id=session.id,
        organization_id=session.organization_id,
        created_by_user_id=session.created_by_user_id,
        interviewer_id=session.interviewer_id,
        interviewer=interviewer,
        ingestion_batch_id=session.ingestion_batch_id,
        review_summaries=session.review_summaries,
        field_confidence=session.field_confidence,
        summary=session.summary,
        interview_rubric=session.interview_rubric,
        corrections=session.corrections,
        entries=[
            SimpleNamespace(
                id=entry.id,
                speaker=entry.speaker,
                content=entry.content,
                topic_id=entry.topic_id,
                question_type=entry.question_type,
                extracted_insights=entry.extracted_insights,
                confidence_updates=entry.confidence_updates,
                sequence_number=entry.sequence_number,
                created_at=entry.created_at,
            )
            for entry in (session.entries or [])
        ],
    )


def _snapshot_profile_for_patch(profile):
    return SimpleNamespace(
        id=profile.id,
        interviewer_id=profile.interviewer_id,
        organization_id=profile.organization_id,
        version=profile.version,
        knowledge_profile=profile.knowledge_profile,
        confidence_by_area=profile.confidence_by_area,
        open_questions=profile.open_questions,
        source_map=profile.source_map,
        last_ingestion_batch_id=profile.last_ingestion_batch_id,
        last_merged_session_id=profile.last_merged_session_id,
    )


async def _run(
    session_id: UUID,
    *,
    apply: bool,
    allow_deterministic_fallback: bool,
) -> None:
    async with get_postgres_session() as db_session:
        service = KnowledgeProfileService(db_session)
        if not service.merge_client and not allow_deterministic_fallback:
            raise SystemExit(
                "ANTHROPIC_API_KEY is required for synthesized transcript repair. "
                "Pass --allow-deterministic-fallback only if raw transcript-evidence "
                "summaries are intentionally acceptable."
            )
        session = await service.onboarding_repository.get_session_by_id(
            session_id,
            include_entries=True,
            include_interviewer=True,
        )
        if not session:
            raise SystemExit(f"Session {session_id} not found")
        if not session.interviewer_id or not session.interviewer:
            raise SystemExit(f"Session {session_id} is not linked to an interviewer")

        profile = await service.profile_repository.get_by_interviewer_id(
            session.interviewer_id,
            for_update=apply,
        )
        if not profile:
            raise SystemExit(
                f"Session {session_id} interviewer has no canonical knowledge profile"
            )

        if not apply:
            session = _snapshot_session_for_patch(session)
            profile = _snapshot_profile_for_patch(profile)
            # End the read transaction before the long LLM dry-run work. The
            # loaded session/profile objects contain the evidence needed to
            # build a patch, and keeping a prod DB transaction open across
            # many model calls can leave rollback with a closed connection.
            await db_session.rollback()

        patch = await _build_repair_patch(
            service,
            session,
            profile,
            apply=apply,
        )
        summary_issues = service.validate_profile_patch_summaries(patch)
        blocking_issues = [
            issue
            for issue in summary_issues
            if issue.get("severity") == "error"
        ]
        warning_issues = [
            issue
            for issue in summary_issues
            if issue.get("severity") == "warning"
        ]
        for issue in warning_issues:
            logging.warning(
                "Topic %s summary warning (%s): %s",
                issue.get("topic_id"),
                issue.get("code"),
                issue.get("message"),
            )

        allowed_blocking_codes = (
            {"raw_transcript_evidence"} if allow_deterministic_fallback else set()
        )
        disallowed_blocking_issues = [
            issue
            for issue in blocking_issues
            if issue.get("code") not in allowed_blocking_codes
        ]
        if disallowed_blocking_issues:
            fallback_hint = (
                " Check Anthropic configuration/model output, or pass "
                "--allow-deterministic-fallback intentionally."
                if any(
                    issue.get("code") == "raw_transcript_evidence"
                    for issue in disallowed_blocking_issues
                )
                else " Check Anthropic configuration/model output."
            )
            raise SystemExit(
                "Transcript repair produced invalid topic summaries; refusing to "
                "continue. Issues: "
                + "; ".join(
                    f"{issue.get('topic_id')}:{issue.get('code')}"
                    for issue in disallowed_blocking_issues
                )
                + "."
                + fallback_hint
            )

        if not apply:
            print(json.dumps(patch, indent=2, default=str))
            return

        await service._apply_profile_patch(
            profile,
            session.interviewer,
            proposed_patch=patch,
            session_id=session.id,
            ingestion_batch_id=session.ingestion_batch_id,
            persist_session_updates=True,
        )
        await db_session.commit()
        print(f"Rebuilt canonical profile from transcript for session {session_id}")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(
        description="Rebuild one interview session merge from raw transcript entries."
    )
    parser.add_argument("session_id", type=UUID)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Persist the rebuilt profile merge. Omit for dry-run JSON output.",
    )
    parser.add_argument(
        "--allow-deterministic-fallback",
        action="store_true",
        help=(
            "Allow raw transcript-evidence summaries if LLM synthesis is unavailable "
            "or fails. By default the script refuses that fallback."
        ),
    )
    args = parser.parse_args()
    asyncio.run(
        _run(
            args.session_id,
            apply=args.apply,
            allow_deterministic_fallback=args.allow_deterministic_fallback,
        )
    )


if __name__ == "__main__":
    main()
