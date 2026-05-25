"""
Knowledge Gap → Product Capture service.

Powers the "Capture demo" resolution path for knowledge gaps classified
``resolution_type='product_capture'``. Bridges the knowledge-gap and Demo
Studio surfaces:

* :meth:`start_capture_for_gap` — atomically flips the gap to a transient
  ``resolving_via_product_capture`` status and creates a new Demo Studio
  session whose ``linked_knowledge_gap_summary_id`` points back at the gap.
* :meth:`reconcile_capture_state` — guarded UPDATE that reverts the
  transient status to ``active`` when the linked session has reached a
  terminal-failure state (failed/abandoned) or is missing entirely (orphan
  caused by a crash between launch phases).
* :meth:`get_capture_state_for_gap` — calls the reconciler, then looks up
  the most-recent non-applied linked session and returns its derived state
  for the gap detail panel.
* :meth:`resolve_gap_with_capture` — applies the captured video to resolve
  the gap by routing through ``KnowledgeGapAssetService._apply_asset_resolution``
  with explicit segment approval, then **unconditionally** fires a full
  prompt-snapshot sync so the newly approved segments propagate to the
  runtime catalog regardless of whether the ``use_all_videos`` toggle
  flipped.
* :meth:`cancel_capture_for_gap` — discard / recapture. Unlinks the session
  and reverts the gap status. Does NOT call any Demo Studio lifecycle
  method — the existing ``stop_session()`` path triggers finalization,
  which would create an unwanted ``OrganizationVideo``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.demo_recording_session import DemoRecordingSession
from db.models.knowledge_gap import KnowledgeGapSummary
from db.models.organization_video import OrganizationVideo
from db.models.video_segment import VideoSegment
from demo_studio.services.session_service import DemoStudioSessionService
from evals.knowledge_gap_asset_service import (
    ASSET_TYPE_VIDEO,
    AssetRef,
    GapNotFoundError,
    GapStateConflictError,
    KGAssetServiceError,
    KnowledgeGapAssetService,
)
from voice_pipeline.services.prompt_snapshot_sync import sync_full_prompt_snapshot

logger = logging.getLogger(__name__)


# ── Constants ─────────────────────────────────────────────────────────────

PRODUCT_CAPTURE_RESOLUTION_TYPE = "product_capture"
STATUS_ACTIVE = "active"
STATUS_RESOLVING = "resolving_via_product_capture"

# Demo Studio session statuses considered "live" — i.e. still able to
# produce a usable capture. A session in any of these states locks the gap
# into ``resolving_via_product_capture``; once it transitions out of this
# set (to ``failed`` / ``abandoned``) the reconciler frees the gap.
_LIVE_SESSION_STATUSES = ("launching", "active", "processing", "complete")

# Resolution types that may NOT use product capture. Centralized so the
# start gate (_assert_eligible_for_capture) and the resolve gate
# (resolve_gap_with_capture) consult one source of truth — prevents
# drift if the policy changes in the future.
INELIGIBLE_CAPTURE_RESOLUTION_TYPES: frozenset[str] = frozenset({"config_change"})


def _is_capture_eligible_resolution_type(summary: KnowledgeGapSummary) -> bool:
    """Single source of truth for which ``resolution_type`` values are
    permitted to use product capture for resolution. Called by both the
    start gate and the resolve gate."""
    return summary.resolution_type not in INELIGIBLE_CAPTURE_RESOLUTION_TYPES

# Grace window for the reconciler. Phase 2 commits the gap status flip
# BEFORE Phase 3 finishes inserting the linked ``demo_recording_sessions``
# row (Phase 3 includes an external Anchor API call that can take a few
# seconds). Without this grace window, a reader that runs between Phase 2
# commit and Phase 3 commit would observe "status=resolving with no live
# linked session" and the reconciler would revert the gap mid-launch,
# defeating consolidator protection. 30s is well above the worst-case
# Phase 3 latency and small enough that genuinely-orphaned rows (process
# crash between Phase 2 and Phase 3) self-heal promptly.
_RECONCILE_GRACE_SECONDS = 30


# ── Errors ────────────────────────────────────────────────────────────────


class KGCaptureServiceError(Exception):
    """Base for capture-service errors. Each subclass maps to an HTTP code."""

    http_status: int = 500
    code: str = "internal_error"

    def __init__(self, message: str, *, body: Optional[dict[str, Any]] = None):
        super().__init__(message)
        self.body = body or {}


class GapNotEligibleForCaptureError(KGCaptureServiceError):
    """Gap is not classified as ``product_capture`` or not in a launchable state."""

    http_status = 422
    code = "gap_not_eligible_for_capture"


class CaptureAlreadyInFlightError(KGCaptureServiceError):
    """A live capture session already covers this gap."""

    http_status = 409
    code = "capture_already_in_flight"


class CaptureNotReadyError(KGCaptureServiceError):
    """Apply was called before the linked session's video is ready."""

    http_status = 422
    code = "capture_not_ready"


class CaptureGapStateConflictError(KGCaptureServiceError):
    http_status = 409
    code = "gap_state_conflict"


class NoInFlightCaptureError(KGCaptureServiceError):
    """No in-flight capture exists to apply / cancel."""

    http_status = 404
    code = "no_in_flight_capture"


# ── Capture state payload ────────────────────────────────────────────────


@dataclass
class CaptureState:
    """Derived in-flight capture state returned to the API."""

    session_id: UUID
    status: str
    started_at: datetime
    completed_at: Optional[datetime]
    organization_video_id: Optional[UUID]
    video_ready: bool
    error_message: Optional[str]
    live_view_url: Optional[str]


# ── Service ───────────────────────────────────────────────────────────────


class KnowledgeGapCaptureService:
    """Service powering the "Capture demo" knowledge-gap resolution flow.

    Construct per-request with the active SQLAlchemy session. Stateless
    otherwise; the inner Demo Studio service is constructed on demand so
    its dependency tree is exercised only when actually launching.
    """

    def __init__(self, session: AsyncSession):
        self.session = session

    # ── Public: launch ───────────────────────────────────────────────────

    async def start_capture_for_gap(
        self,
        *,
        org_id: UUID,
        user_id: UUID,
        summary_id: UUID,
        title: str,
        initial_url: str,
    ) -> dict[str, Any]:
        """Launch a Demo Studio session linked to this knowledge gap.

        Phase 1 (no lock) — fast pre-validate: org/state/resolution_type and
        absence of any live linked session. Phase 2 (short txn) —
        ``SELECT FOR UPDATE`` re-verify, flip gap to ``resolving_via_product_capture``
        and commit. Phase 3 — create the Demo Studio session with the FK set
        in a single commit. On Phase 3 failure, atomically revert the gap
        status; if the revert itself fails, the reconciler will self-heal on
        the next read.
        """
        # ── Phase 1: pre-validate (no lock) ────────────────────────────
        summary = await self._load_summary_for_org(summary_id, org_id)
        self._assert_eligible_for_capture(summary)
        await self._assert_no_live_linked_session(summary_id)

        # ── Phase 2: lock and flip ─────────────────────────────────────
        try:
            locked = await self._load_summary_for_org_locked(summary_id, org_id)
            self._assert_eligible_for_capture(locked)
            # Re-check live linked session inside the lock to close the race
            # where another caller raced past Phase 1.
            await self._assert_no_live_linked_session(summary_id)
            locked.status = STATUS_RESOLVING
            await self.session.flush()
            await self.session.commit()
        except KGCaptureServiceError:
            await self.session.rollback()
            raise
        except Exception:
            await self.session.rollback()
            raise

        # ── Phase 3: create session ────────────────────────────────────
        try:
            studio_service = DemoStudioSessionService(self.session)
            recording_session = await studio_service.create_session(
                organization_id=org_id,
                created_by_user_id=user_id,
                title=title.strip() if title and title.strip() else None,
                timezone_name=None,
                initial_url=initial_url.strip() if initial_url else None,
                link_to_knowledge_gap_summary_id=summary_id,
            )
        except Exception:
            # Best-effort revert; reconciler is the backstop.
            try:
                await self.session.execute(
                    update(KnowledgeGapSummary)
                    .where(
                        KnowledgeGapSummary.id == summary_id,
                        KnowledgeGapSummary.status == STATUS_RESOLVING,
                    )
                    .values(status=STATUS_ACTIVE)
                )
                await self.session.commit()
            except Exception:
                logger.exception(
                    "Failed to revert knowledge-gap status after capture launch failure; "
                    "reconciler will self-heal on next read (summary_id=%s)",
                    summary_id,
                )
                try:
                    await self.session.rollback()
                except Exception:
                    pass
            raise

        return {
            "session_id": recording_session.id,
            "status": recording_session.status,
            "live_view_url": recording_session.live_view_url,
            "created_at": recording_session.created_at,
        }

    # ── Public: reconcile orphan / terminal transient state ──────────────

    async def reconcile_capture_state(self, summary_id: UUID) -> None:
        """Atomically revert ``resolving_via_product_capture`` to ``active``
        when the linked session is missing or has terminated.

        Guarded UPDATE with a single SQL statement; no read-modify-write race
        possible. Includes a ``_RECONCILE_GRACE_SECONDS`` window on
        ``updated_at`` so the in-flight Phase 3 of ``start_capture_for_gap``
        (external Anchor API call + session row insert) cannot be reverted
        out from under itself. Emits an INFO log when a row is actually
        changed.
        """
        stmt = text(
            """
            UPDATE knowledge_gap_summaries
               SET status = :active
             WHERE id = :summary_id
               AND status = :resolving
               AND updated_at < NOW() - (:grace_seconds * INTERVAL '1 second')
               AND NOT EXISTS (
                   SELECT 1
                     FROM demo_recording_sessions ds
                    WHERE ds.linked_knowledge_gap_summary_id = :summary_id
                      AND ds.status = ANY(:live_statuses)
               )
            """
        )
        result = await self.session.execute(
            stmt,
            {
                "summary_id": str(summary_id),
                "active": STATUS_ACTIVE,
                "resolving": STATUS_RESOLVING,
                "grace_seconds": _RECONCILE_GRACE_SECONDS,
                "live_statuses": list(_LIVE_SESSION_STATUSES),
            },
        )
        rows_affected = result.rowcount or 0
        # Always commit so the implicit transaction the UPDATE opened is
        # closed cleanly, even when no row changed. Keeps the shared session
        # in a clean state for the caller's subsequent reads.
        await self.session.commit()
        if rows_affected > 0:
            logger.info(
                "kg.capture.reconcile.reverted",
                extra={
                    "summary_id": str(summary_id),
                    "prior_status": STATUS_RESOLVING,
                    "new_status": STATUS_ACTIVE,
                    "reason": "orphan_or_linked_session_terminal",
                },
            )

    # ── Public: derive in-flight capture state ───────────────────────────

    async def get_capture_state_for_gap(
        self,
        *,
        org_id: UUID,
        summary_id: UUID,
    ) -> Optional[CaptureState]:
        """Return the in-flight capture state for a gap, or None.

        Always reconciles first so callers see a consistent state.
        Considers only sessions in :data:`_LIVE_SESSION_STATUSES` and only
        when their resulting ``organization_video_id`` is not already the
        gap's ``resolved_by_organization_video_id`` (i.e. not yet applied).
        """
        await self.reconcile_capture_state(summary_id)

        summary = await self._load_summary_for_org(summary_id, org_id)
        # If the gap is already resolved, nothing to surface.
        if summary.status not in (STATUS_ACTIVE, STATUS_RESOLVING):
            return None

        result = await self.session.execute(
            select(DemoRecordingSession)
            .where(
                DemoRecordingSession.linked_knowledge_gap_summary_id == summary_id,
                DemoRecordingSession.organization_id == org_id,
                DemoRecordingSession.status.in_(_LIVE_SESSION_STATUSES),
            )
            .order_by(DemoRecordingSession.created_at.desc())
            .limit(1)
        )
        session_row = result.scalar_one_or_none()
        if session_row is None:
            return None

        # Skip if this session's resulting video is already the resolving asset.
        if (
            session_row.organization_video_id is not None
            and summary.resolved_by_organization_video_id == session_row.organization_video_id
        ):
            return None

        video_ready = False
        if session_row.status == "complete" and session_row.organization_video_id is not None:
            video_ready = await self._is_captured_video_ready(
                session_row.organization_video_id
            )

        return CaptureState(
            session_id=session_row.id,
            status=session_row.status,
            started_at=session_row.created_at,
            completed_at=session_row.completed_at,
            organization_video_id=session_row.organization_video_id,
            video_ready=video_ready,
            error_message=session_row.error_message,
            live_view_url=session_row.live_view_url,
        )

    async def batch_get_capture_states(
        self,
        *,
        org_id: UUID,
        summary_ids: list[UUID],
    ) -> dict[UUID, CaptureState]:
        """Batched variant for the list endpoint to avoid N+1.

        Reconciles each summary, then issues a single query for all eligible
        live sessions linked to the given summaries. Returns a map keyed by
        ``summary_id``; absent keys = no in-flight capture.
        """
        if not summary_ids:
            return {}

        # Reconciliation is per-summary by design (each issues its own guarded
        # UPDATE); short and cheap.
        for sid in summary_ids:
            try:
                await self.reconcile_capture_state(sid)
            except Exception:
                logger.warning(
                    "Reconcile failed during batch capture state lookup; continuing "
                    "(summary_id=%s)",
                    sid,
                    exc_info=True,
                )

        summaries_result = await self.session.execute(
            select(
                KnowledgeGapSummary.id,
                KnowledgeGapSummary.status,
                KnowledgeGapSummary.resolved_by_organization_video_id,
            ).where(
                KnowledgeGapSummary.id.in_(summary_ids),
                KnowledgeGapSummary.organization_id == org_id,
            )
        )
        summary_rows = {
            sid: (status, resolved_vid)
            for sid, status, resolved_vid in summaries_result.all()
        }

        sessions_result = await self.session.execute(
            select(DemoRecordingSession)
            .where(
                DemoRecordingSession.linked_knowledge_gap_summary_id.in_(summary_ids),
                DemoRecordingSession.organization_id == org_id,
                DemoRecordingSession.status.in_(_LIVE_SESSION_STATUSES),
            )
            .order_by(DemoRecordingSession.created_at.desc())
        )
        # Pick the most-recent per summary (rows already ordered DESC).
        most_recent_by_summary: dict[UUID, DemoRecordingSession] = {}
        for ds in sessions_result.scalars().all():
            if ds.linked_knowledge_gap_summary_id is None:
                continue
            most_recent_by_summary.setdefault(ds.linked_knowledge_gap_summary_id, ds)

        states: dict[UUID, CaptureState] = {}
        for sid, ds in most_recent_by_summary.items():
            summary_meta = summary_rows.get(sid)
            if summary_meta is None:
                continue
            status, resolved_vid = summary_meta
            if status not in (STATUS_ACTIVE, STATUS_RESOLVING):
                continue
            if ds.organization_video_id is not None and resolved_vid == ds.organization_video_id:
                continue
            video_ready = False
            if ds.status == "complete" and ds.organization_video_id is not None:
                video_ready = await self._is_captured_video_ready(ds.organization_video_id)
            states[sid] = CaptureState(
                session_id=ds.id,
                status=ds.status,
                started_at=ds.created_at,
                completed_at=ds.completed_at,
                organization_video_id=ds.organization_video_id,
                video_ready=video_ready,
                error_message=ds.error_message,
                live_view_url=ds.live_view_url,
            )
        return states

    # ── Public: apply (resolve) ──────────────────────────────────────────

    async def resolve_gap_with_capture(
        self,
        *,
        org_id: UUID,
        user_id: UUID,
        summary_id: UUID,
    ) -> KnowledgeGapSummary:
        """Apply the captured video to resolve the gap.

        Atomically: validates the gap is in ``resolving_via_product_capture``
        with resolution_type ``product_capture``, finds the linked complete
        session whose ``organization_video`` is ready (status=ready,
        segment_count>0), then routes through
        :meth:`KnowledgeGapAssetService._apply_asset_resolution` with all
        segment IDs of that video so they enter the prompt-facing catalog
        atomically with the resolve. After the apply commits, fires a
        single unconditional ``sync_full_prompt_snapshot``.
        """
        # Pre-lock validation read.
        summary = await self._load_summary_for_org(summary_id, org_id)
        if summary.status != STATUS_RESOLVING:
            raise CaptureGapStateConflictError(
                f"Gap is not in product-capture state (status={summary.status})"
            )
        if not _is_capture_eligible_resolution_type(summary):
            raise GapNotEligibleForCaptureError(
                f"Capture resolution is not available for "
                f"resolution_type={summary.resolution_type!r}"
            )

        # Pick the linked complete session whose video is ready. There should
        # be exactly one non-applied live session per gap at any given moment
        # (Phase 2 lock + 409 guard at start time). We don't lock the session
        # row here — its FK is the lookup key; the gap's row lock inside
        # ``_apply_asset_resolution`` is what serialises concurrent applies.
        result = await self.session.execute(
            select(DemoRecordingSession)
            .where(
                DemoRecordingSession.linked_knowledge_gap_summary_id == summary_id,
                DemoRecordingSession.organization_id == org_id,
                DemoRecordingSession.status == "complete",
            )
            .order_by(DemoRecordingSession.created_at.desc())
            .limit(1)
        )
        session_row = result.scalar_one_or_none()
        if session_row is None or session_row.organization_video_id is None:
            raise CaptureNotReadyError("Linked Demo Studio session has not finalized a video yet")

        video_id = session_row.organization_video_id
        if not await self._is_captured_video_ready(video_id):
            raise CaptureNotReadyError(
                "Captured video is still processing or has no segments"
            )

        # Load segment IDs for the captured video. Iterable cast to a list to
        # avoid SQLAlchemy expiration after the inner commit.
        seg_id_result = await self.session.execute(
            select(VideoSegment.id).where(
                VideoSegment.organization_video_id == video_id
            )
        )
        segment_ids = [row[0] for row in seg_id_result.all()]
        if not segment_ids:
            # Shouldn't happen — _is_captured_video_ready already validated
            # segment_count>0 — but defend in depth.
            raise CaptureNotReadyError("Captured video has no segments to approve")

        # Route through the shared apply helper. Bypass the standard
        # "attachable" gate (product_capture has its own gating above) and
        # permit the transient resolving status.
        asset_service = KnowledgeGapAssetService(self.session)
        outcome = await asset_service._apply_asset_resolution(
            summary_id=summary_id,
            asset_ref=AssetRef(asset_type=ASSET_TYPE_VIDEO, asset_id=video_id),
            user_id=user_id,
            org_id=org_id,
            enable_toggle=True,
            activate_deck=False,
            segment_ids_to_approve=segment_ids,
            require_attachable=False,
            allowed_statuses=(STATUS_RESOLVING,),
        )

        # Unconditional full sync — the apply helper itself does not sync.
        # Required so newly-approved segments propagate to the runtime prompt
        # even when ``use_all_videos`` was already enabled and no toggle
        # actually flipped.
        try:
            await sync_full_prompt_snapshot(org_id, user_id)
        except Exception:
            # Best-effort; sync helpers already swallow errors internally,
            # but defend in depth.
            logger.exception(
                "Full prompt snapshot sync failed after product-capture resolve "
                "(summary_id=%s, org_id=%s)",
                summary_id,
                org_id,
            )

        return outcome.summary

    # ── Public: discard / recapture ──────────────────────────────────────

    async def cancel_capture_for_gap(
        self,
        *,
        org_id: UUID,
        user_id: UUID,
        summary_id: UUID,
    ) -> KnowledgeGapSummary:
        """Discard the in-flight capture: unlink the session, revert gap status.

        Does NOT call any Demo Studio lifecycle method (no stop, no cancel).
        The unlinked session continues running under its normal lifecycle —
        the user can stop / abandon it from the Demo Studio surface or close
        the tab and let the stale-session reaper handle it.
        """
        locked = await self._load_summary_for_org_locked(summary_id, org_id)
        if locked.status != STATUS_RESOLVING:
            raise NoInFlightCaptureError(
                f"Gap is not in product-capture state (status={locked.status})"
            )

        await self.session.execute(
            update(DemoRecordingSession)
            .where(
                DemoRecordingSession.linked_knowledge_gap_summary_id == summary_id,
                DemoRecordingSession.organization_id == org_id,
            )
            .values(linked_knowledge_gap_summary_id=None)
        )
        locked.status = STATUS_ACTIVE
        await self.session.flush()
        await self.session.commit()
        await self.session.refresh(locked)

        logger.info(
            "kg.capture.cancelled",
            extra={
                "summary_id": str(summary_id),
                "org_id": str(org_id),
                "user_id": str(user_id),
            },
        )
        return locked

    # ── Internal helpers ─────────────────────────────────────────────────

    async def _load_summary_for_org(
        self, summary_id: UUID, org_id: UUID
    ) -> KnowledgeGapSummary:
        result = await self.session.execute(
            select(KnowledgeGapSummary).where(
                KnowledgeGapSummary.id == summary_id,
                KnowledgeGapSummary.organization_id == org_id,
            )
        )
        summary = result.scalar_one_or_none()
        if summary is None:
            raise GapNotFoundError(f"Knowledge gap summary {summary_id} not found")
        return summary

    async def _load_summary_for_org_locked(
        self, summary_id: UUID, org_id: UUID
    ) -> KnowledgeGapSummary:
        result = await self.session.execute(
            select(KnowledgeGapSummary)
            .where(
                KnowledgeGapSummary.id == summary_id,
                KnowledgeGapSummary.organization_id == org_id,
            )
            .with_for_update()
        )
        summary = result.scalar_one_or_none()
        if summary is None:
            raise GapNotFoundError(f"Knowledge gap summary {summary_id} not found")
        return summary

    @staticmethod
    def _assert_eligible_for_capture(summary: KnowledgeGapSummary) -> None:
        if summary.status != STATUS_ACTIVE:
            raise GapNotEligibleForCaptureError(
                f"Gap is not active (status={summary.status})"
            )
        if not _is_capture_eligible_resolution_type(summary):
            raise GapNotEligibleForCaptureError(
                f"Capture resolution is not available for "
                f"resolution_type={summary.resolution_type!r}"
            )

    async def _assert_no_live_linked_session(self, summary_id: UUID) -> None:
        result = await self.session.execute(
            select(func.count(DemoRecordingSession.id)).where(
                DemoRecordingSession.linked_knowledge_gap_summary_id == summary_id,
                DemoRecordingSession.status.in_(("launching", "active", "processing")),
            )
        )
        count = int(result.scalar() or 0)
        if count > 0:
            raise CaptureAlreadyInFlightError(
                "A capture session is already in flight for this gap"
            )

    async def _is_captured_video_ready(self, video_id: UUID) -> bool:
        """Mirror :meth:`KnowledgeGapAssetService._is_video_ready` semantics.

        Video readiness for the product-capture apply path requires
        ``status='ready'`` AND at least one segment. Bypasses the asset
        service's preflight cache; this is a cheap single-row + count read.
        """
        video_row = await self.session.execute(
            select(OrganizationVideo.status).where(OrganizationVideo.id == video_id)
        )
        status = video_row.scalar_one_or_none()
        if status != "ready":
            return False

        seg_count_row = await self.session.execute(
            select(func.count(VideoSegment.id)).where(
                VideoSegment.organization_video_id == video_id
            )
        )
        return int(seg_count_row.scalar() or 0) > 0
