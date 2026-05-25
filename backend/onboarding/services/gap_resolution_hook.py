"""
Centralized hook that marks any knowledge gaps linked to a completed
onboarding training session as resolved.

Called from every session-completion path so a gap-driven training session
always closes the loop on its source gap, regardless of which finish button
the user took:

* ``ReviewService.confirm_review`` — modern review → confirm flow
* ``public_complete_interview`` — legacy direct-complete flow

Best-effort + idempotent: any per-gap failure is logged and suppressed so a
gap-resolution hiccup never blocks session completion. ``mark_resolved_by_
training_session`` itself is a no-op on already-resolved/dismissed gaps,
so duplicate calls and parallel manual resolutions are both safe.

This module also owns ``trigger_prompt_regeneration_for_session`` — the
auto-deploy step that runs the live SalesAgent prompt regeneration after
a gap-resolution session merges its findings into the canonical knowledge
profile. Scoped here (not in ``confirm_review``) so the auto-regen is
gap-resolution-specific: regular Open Questions / Continue Training
sessions retain manual-regen behavior.
"""

import logging
from typing import Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


async def resolve_linked_gaps_for_session(session, db_session: AsyncSession) -> None:
    """Mark every knowledge gap referenced by ``session.resolving_gap_summary_ids``
    as resolved with training-session attribution.

    ``session`` is an ``OnboardingInterviewerSession`` row; ``db_session`` is
    the active SQLAlchemy session that owns the surrounding transaction. This
    helper does not commit — the caller is responsible for committing the
    transaction that contains the rest of the session-completion writes.
    """
    gap_ids = list(session.resolving_gap_summary_ids or [])
    if not gap_ids:
        return

    # Lazy import: avoids a module-level cross-domain dependency on the
    # evals package. Onboarding is the canonical owner of session-completion
    # flow; the gap-resolution writeback is a thin reach across modules.
    from evals.knowledge_gap_service import KnowledgeGapService

    kg_service = KnowledgeGapService(db_session)
    for gid in gap_ids:
        try:
            await kg_service.mark_resolved_by_training_session(
                summary_id=gid,
                organization_id=str(session.organization_id),
                training_session_id=session.id,
                resolved_by_user_id=session.created_by_user_id,
            )
        except Exception:
            logger.exception(
                "Failed to mark gap %s resolved from session %s",
                gid,
                session.id,
            )


async def trigger_prompt_regeneration_for_session(
    *,
    db_session: AsyncSession,
    interviewer_id: UUID,
    organization_id: UUID,
    acting_user_id: Optional[UUID],
    resolving_gap_summary_ids: Optional[list] = None,
) -> None:
    """Auto-deploy: kick off live-prompt regeneration after a gap-resolution
    session merges into the canonical knowledge profile.

    Called from ``ReviewService.confirm_review`` *after* the session-completion
    commit, gated on ``session.resolving_gap_summary_ids`` being non-empty.
    This scopes auto-regen to gap-resolution sessions only — regular Open
    Questions / Continue Training sessions retain manual-regen behavior.

    Skip cases (each logged, none raise):

    * ``interviewer.prompt_status`` is not ``'stale'`` — either the impact
      assessor judged the merge non-material (``'up_to_date'``), a regen is
      already in flight (``'regenerating'``), or there's no baseline yet
      (``NULL``). Nothing to deploy in any of those.
    * ``interviewer.website_url`` is missing — the config generator's
      lightweight refresh path requires a URL for the LLM call.
    * Org has no existing ``SalesAgent`` — auto-firing the heavy
      first-time-setup path silently would surprise the user; manual
      onboarding is the right entry point for that case.

    On match: invokes ``SalesAgentConfigGeneratorService.start_generation_job``
    which (a) flips ``interviewer.prompt_status='regenerating'`` synchronously,
    (b) dispatches the actual LLM-driven regeneration via
    ``asyncio.create_task``, and (c) on completion writes the new
    ``SalesAgent.company_prompt_body``, syncs to Langfuse as a new active
    prompt version (label=``production``), persists a matching
    ``PromptVersionMetadata`` row (``source_type='db_snapshot'``), and flips
    ``prompt_status='up_to_date'``.

    Best-effort: any failure here is logged and swallowed. The gap stays
    resolved (already committed before this runs); the prompt stays
    ``'stale'`` if the trigger fails, and the user can still regenerate
    manually from the InterviewerDetailPage.
    """
    try:
        # Lazy imports — avoid module-level cross-domain dependencies on
        # ``sales_agents`` from the onboarding services layer. Mirrors the
        # pattern used elsewhere in this module.
        from db.repositories.onboarding_repository import OnboardingRepository
        from db.repositories.sales_agent_repository import SalesAgentRepository
        from sales_agents.config_generation_service import (
            SalesAgentConfigGeneratorService,
        )

        onboarding_repo = OnboardingRepository(db_session)
        interviewer = await onboarding_repo.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            logger.warning(
                "Auto-regen skipped: interviewer %s not found", interviewer_id
            )
            return

        prompt_status = (interviewer.prompt_status or "").lower()
        if prompt_status != "stale":
            logger.info(
                "Auto-regen skipped: interviewer %s prompt_status=%r "
                "(only 'stale' is auto-regenerated)",
                interviewer_id,
                prompt_status,
            )
            return

        website_url = (interviewer.website_url or "").strip()
        if not website_url:
            logger.warning(
                "Auto-regen skipped: interviewer %s has no website_url",
                interviewer_id,
            )
            return

        sales_agent_repo = SalesAgentRepository(db_session)
        existing_agent = await sales_agent_repo.get_by_organization_id(
            organization_id
        )
        if not existing_agent:
            logger.info(
                "Auto-regen skipped: org %s has no existing SalesAgent "
                "(first-time setup must be initiated manually)",
                organization_id,
            )
            return

        # Coerce the JSONB list elements to UUIDs for the writeback target.
        # The session column stores them as JSON strings; the config
        # generator's writeback expects UUIDs for the WHERE-IN clause.
        attribute_gap_ids: Optional[list] = None
        if resolving_gap_summary_ids:
            try:
                attribute_gap_ids = [
                    gid if isinstance(gid, UUID) else UUID(str(gid))
                    for gid in resolving_gap_summary_ids
                ]
            except (ValueError, TypeError) as cast_error:
                logger.warning(
                    "Auto-regen attribution skipped: could not parse gap ids "
                    "%r as UUIDs: %s",
                    resolving_gap_summary_ids,
                    cast_error,
                )
                attribute_gap_ids = None

        gen_service = SalesAgentConfigGeneratorService()
        await gen_service.start_generation_job(
            organization_id=organization_id,
            company_website_url=website_url,
            presentation_deck_id=None,
            acting_user_id=acting_user_id,
            db_session=db_session,
            attribute_to_gap_summary_ids=attribute_gap_ids,
        )
        logger.info(
            "Auto-regen kicked off for interviewer %s after gap-resolution "
            "session (org=%s, user=%s)",
            interviewer_id,
            organization_id,
            acting_user_id,
        )
    except Exception:
        logger.exception(
            "Auto-regen failed for interviewer %s; gap resolution unaffected, "
            "prompt remains stale, manual regeneration still available",
            interviewer_id,
        )
