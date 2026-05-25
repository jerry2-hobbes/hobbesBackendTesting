"""
Business logic for managed demo studio sessions.
"""

import asyncio
import math
import json
import logging
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import tempfile
from typing import Optional
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from uuid import UUID

import httpx
from PIL import Image, ImageDraw
from sqlalchemy.ext.asyncio import AsyncSession

from db.repositories.demo_recording_event_repository import DemoRecordingEventRepository
from db.repositories.demo_recording_session_repository import DemoRecordingSessionRepository
from db.repositories.organization_video_repository import OrganizationVideoRepository
from services.storage_service import storage_service
from .anchor_service import (
    AnchorRecording,
    anchor_service,
    anchor_session_max_duration_minutes,
    build_fullscreen_live_view_url,
    timezone_to_region,
)
from .capture_service import capture_service
from .url_safety import normalize_public_browser_url

logger = logging.getLogger(__name__)

# Module-level set tracking session IDs that currently have a recovery task
# in flight.  This prevents duplicate concurrent recovery tasks from being
# scheduled by the disconnect callback, stale-expiry loop, and sweeper.
_recovery_in_progress: set[str] = set()

# Module-level set tracking session IDs whose finalization background task
# is currently running.  The stale-processing sweeper skips these so it
# doesn't mark a legitimately-running finalization as 'failed'.
_finalization_in_progress: set[str] = set()


def _env_flag(name: str, default: bool) -> bool:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    return raw_value.strip().lower() in {"1", "true", "yes", "on"}


def demo_studio_cursor_overlay_enabled() -> bool:
    return _env_flag("DEMO_STUDIO_CURSOR_OVERLAY_ENABLED", False)


class DemoStudioSessionService:
    """Coordinates Anchor Browser session lifecycle and event persistence."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        session_repository: DemoRecordingSessionRepository | None = None,
        event_repository: DemoRecordingEventRepository | None = None,
        organization_video_repository: OrganizationVideoRepository | None = None,
        anchor=anchor_service,
        capture=capture_service,
        storage=storage_service,
        video_fetcher=None,
        audio_fetcher=None,
        media_muxer=None,
        media_trimmer=None,
        cursor_overlay_renderer=None,
        segmentation_runner=None,
        background_scheduler=None,
    ):
        self.session = session
        self.session_repository = session_repository or DemoRecordingSessionRepository(session)
        self.event_repository = event_repository or DemoRecordingEventRepository(session)
        self.organization_video_repository = (
            organization_video_repository or OrganizationVideoRepository(session)
        )
        self.anchor = anchor
        self.capture = capture
        self.storage = storage
        self.video_fetcher = video_fetcher or self._download_remote_artifact
        self.audio_fetcher = audio_fetcher or self._download_remote_artifact
        self.media_muxer = media_muxer or self._mux_video_with_audio
        self.media_trimmer = media_trimmer or self._trim_video_ranges
        self.cursor_overlay_renderer = cursor_overlay_renderer or self._overlay_cursor_on_video
        self.segmentation_runner = segmentation_runner or self._schedule_auto_segmentation
        self.background_scheduler = background_scheduler or asyncio.create_task

    async def list_sessions(self, organization_id: UUID, *, limit: int, offset: int):
        try:
            await self._expire_stale_active_sessions()
        except Exception:
            logger.warning("Failed to expire stale active sessions", exc_info=True)
        # ``_expire_stale_active_sessions`` is best-effort cleanup, and several
        # nested ``try/except`` blocks inside it swallow query failures without
        # rolling back.  A swallowed failure leaves the AsyncSession's
        # underlying Postgres transaction in an aborted state, which causes
        # the subsequent SELECTs below to raise
        # ``InFailedSQLTransactionError`` — surfaced to the UI as an empty
        # Recordings list on the Product Studio page.  Roll back unconditionally
        # so the read always starts with a clean transaction.  After successful
        # ``commit()`` calls there is no active transaction, so this is a no-op
        # in the happy path.
        try:
            await self.session.rollback()
        except Exception:
            logger.warning(
                "Rollback before listing demo studio sessions failed",
                exc_info=True,
            )
        sessions = await self.session_repository.list_for_organization(
            organization_id,
            limit=limit,
            offset=offset,
        )
        total = await self.session_repository.count_for_organization(organization_id)
        return sessions, total

    async def get_session(self, session_id: str):
        recording_session = await self.session_repository.get_by_id(session_id)
        if not recording_session:
            return None

        await self._attach_live_view_variants(recording_session)
        return recording_session

    async def reconnect_session(self, session_id: str):
        """Re-establish the CDP capture connection for an active or abandoned session.

        If the Anchor browser is still alive and the backend capture connection
        has dropped (e.g. due to a page refresh), this method reconnects the
        CDP websocket and resumes event capture.  Sessions that were marked
        ``abandoned`` by the disconnect callback are restored to ``active``.

        Returns the recording session with live view URLs attached, or *None*
        if the session does not exist.

        Raises :class:`ValueError` for sessions in a terminal state and
        :class:`RuntimeError` when the Anchor browser is unreachable.
        """
        recording_session = await self.session_repository.get_by_id(session_id)
        if not recording_session:
            return None

        if recording_session.status in ("complete", "processing", "failed"):
            raise ValueError(
                f"Session cannot be reconnected (status={recording_session.status})"
            )

        external_session_id = recording_session.browserbase_session_id
        if not external_session_id:
            raise ValueError("Session has no Anchor browser session ID")

        # Verify the Anchor browser is still alive.
        try:
            await self.anchor.get_session(external_session_id)
        except Exception as exc:
            raise RuntimeError(
                "Anchor browser session is no longer available"
            ) from exc

        # Reconstruct the full CDP URL from the stored (key-stripped)
        # value and the current ANCHOR_API_KEY env var.
        stripped_cdp_url = getattr(recording_session, "cdp_url", None)
        if not stripped_cdp_url:
            raise RuntimeError(
                "No CDP URL stored for this session"
            )
        cdp_url = self._reconstruct_cdp_url(stripped_cdp_url)

        sid = str(recording_session.id)

        # Only re-establish capture if the existing connection is gone.
        if not self.capture.has_active_capture(sid):
            await self.capture.start_capture(cdp_url, sid)
            self.capture.register_on_disconnect(
                sid, self._make_on_disconnect_callback()
            )

        # Restore abandoned sessions back to active.  The background recovery
        # task (if scheduled) will exit cleanly because it re-reads the
        # session and bails when status != "abandoned".
        if recording_session.status == "abandoned":
            updated = await self.session_repository.update_session(
                session_id,
                status="active",
                completed_at=None,
            )
            recording_session = updated or recording_session

        await self._attach_live_view_variants(recording_session)
        return recording_session

    async def keepalive_session(self, session_id: str):
        """Send a lightweight CDP ping to keep the Anchor browser alive.

        This prevents Anchor's idle timeout from killing the session while
        the user has paused recording.  Best-effort — failures are logged
        but not raised.
        """
        recording_session = await self.session_repository.get_by_id(session_id)
        if not recording_session:
            return None

        if recording_session.status not in ("active", "launching"):
            return recording_session

        sid = str(recording_session.id)
        if not self.capture.has_active_capture(sid):
            return recording_session

        try:
            await self.capture.send_command(sid, "Runtime.evaluate", {"expression": "1"})
        except Exception:
            logger.warning(
                "Keepalive ping failed for session %s; Anchor may idle-timeout",
                session_id,
                exc_info=True,
            )

        return recording_session

    async def get_events(self, session_id: str):
        return await self.event_repository.list_for_session(session_id)

    async def mark_timing_event(
        self,
        session_id: str,
        *,
        event_type: str,
        client_elapsed_ms: int | None = None,
    ):
        recording_session = await self.session_repository.get_by_id(session_id)
        if not recording_session:
            return None

        if not recording_session.created_at:
            raise ValueError("Session is missing created_at timestamp.")

        event_to_field = {
            "visible": "visible_start_ms",
            "narration_start": "narration_start_ms",
        }
        field_name = event_to_field.get(event_type)
        if not field_name:
            raise ValueError(f"Unsupported timing event: {event_type}")

        existing_value = getattr(recording_session, field_name, None)
        if existing_value is not None:
            return recording_session

        now = datetime.now(timezone.utc)
        server_offset_ms = max(
            0,
            int((now - recording_session.created_at).total_seconds() * 1000),
        )

        # Prefer the client-provided elapsed time when available.  The client
        # captures the timestamp at the exact moment the event occurs (e.g.
        # right before MediaRecorder.start() for narration_start), so it is
        # more accurate than the server timestamp which includes network
        # round-trip time.  We only reject the client value when it is
        # negative or when it diverges wildly from the server value
        # (> 60 s difference), which would indicate client clock skew.
        MAX_CLOCK_SKEW_MS = 60_000
        if (
            client_elapsed_ms is not None
            and client_elapsed_ms >= 0
            and abs(server_offset_ms - client_elapsed_ms) < MAX_CLOCK_SKEW_MS
        ):
            if server_offset_ms != client_elapsed_ms:
                logger.info(
                    "Using client_elapsed_ms=%d instead of server_offset_ms=%d "
                    "for %s on session %s (delta=%dms)",
                    client_elapsed_ms,
                    server_offset_ms,
                    event_type,
                    session_id,
                    server_offset_ms - client_elapsed_ms,
                )
            offset_ms = client_elapsed_ms
        else:
            if client_elapsed_ms is not None and abs(server_offset_ms - client_elapsed_ms) >= MAX_CLOCK_SKEW_MS:
                logger.warning(
                    "Ignoring client_elapsed_ms=%d for %s on session %s; "
                    "server_offset_ms=%d differs by %dms (possible clock skew)",
                    client_elapsed_ms,
                    event_type,
                    session_id,
                    server_offset_ms,
                    abs(server_offset_ms - client_elapsed_ms),
                )
            offset_ms = server_offset_ms

        updated_session = await self.session_repository.update_session(
            session_id,
            **{field_name: offset_ms},
        )
        return updated_session or recording_session

    # ------------------------------------------------------------------
    #  Pause / Resume
    # ------------------------------------------------------------------

    @classmethod
    def _updated_recording_controls_payload(
        cls,
        recording_session,
        *,
        active_pause_start_ms: int | None = ...,
        new_pause_interval: dict[str, int] | None = None,
    ) -> dict:
        """Build an updated ``planned_walkthrough_json`` dict with recording
        controls merged in.  Uses sentinel ``...`` for *active_pause_start_ms*
        so callers can explicitly pass ``None`` to clear it."""
        existing = getattr(recording_session, "planned_walkthrough_json", None) or {}
        controls = dict(existing.get("recording_controls", {}))

        if active_pause_start_ms is not ...:
            if active_pause_start_ms is None:
                controls.pop("active_pause_start_ms", None)
            else:
                controls["active_pause_start_ms"] = active_pause_start_ms

        if new_pause_interval is not None:
            intervals = list(controls.get("pause_intervals_ms", []))
            intervals.append(new_pause_interval)
            controls["pause_intervals_ms"] = intervals

        updated = dict(existing)
        updated["recording_controls"] = controls
        return updated

    async def pause_session(
        self, session_id: str, *, client_elapsed_ms: int | None = None,
    ):
        """Pause an active recording session.

        Stores the current elapsed-ms timestamp as ``active_pause_start_ms``
        inside ``planned_walkthrough_json.recording_controls``.

        Raises :class:`ValueError` if the session is not in a pauseable state.
        """
        recording_session = await self.session_repository.get_by_id_for_update(session_id)
        if not recording_session:
            return None

        if recording_session.status != "active":
            raise ValueError(
                f"Session cannot be paused (status={recording_session.status})"
            )
        if recording_session.narration_start_ms is None:
            raise ValueError("Cannot pause before narration has started")

        controls = self._recording_controls(recording_session)
        if controls.get("active_pause_start_ms") is not None:
            raise ValueError("Session is already paused")

        elapsed_ms = self._resolve_elapsed_ms(recording_session, client_elapsed_ms)
        updated_json = self._updated_recording_controls_payload(
            recording_session, active_pause_start_ms=elapsed_ms,
        )

        updated = await self.session_repository.update_session(
            session_id, planned_walkthrough_json=updated_json,
        )
        return updated or recording_session

    async def resume_session(
        self, session_id: str, *, client_elapsed_ms: int | None = None,
    ):
        """Resume a paused recording session.

        Clears ``active_pause_start_ms`` and appends the completed pause
        interval to ``pause_intervals_ms``.

        Raises :class:`ValueError` if the session is not currently paused.
        """
        recording_session = await self.session_repository.get_by_id_for_update(session_id)
        if not recording_session:
            return None

        if recording_session.status != "active":
            raise ValueError(
                f"Session cannot be resumed (status={recording_session.status})"
            )

        controls = self._recording_controls(recording_session)
        pause_start = controls.get("active_pause_start_ms")
        if pause_start is None:
            raise ValueError("Session is not currently paused")

        elapsed_ms = self._resolve_elapsed_ms(recording_session, client_elapsed_ms)
        pause_interval = {"start_ms": int(pause_start), "end_ms": elapsed_ms}

        updated_json = self._updated_recording_controls_payload(
            recording_session,
            active_pause_start_ms=None,
            new_pause_interval=pause_interval,
        )

        updated = await self.session_repository.update_session(
            session_id, planned_walkthrough_json=updated_json,
        )
        return updated or recording_session

    async def create_session(
        self,
        *,
        organization_id: UUID,
        created_by_user_id: UUID,
        title: Optional[str],
        timezone_name: Optional[str],
        initial_url: Optional[str] = None,
        link_to_knowledge_gap_summary_id: Optional[UUID] = None,
    ):
        """Create a managed Demo Studio recording session.

        The optional ``link_to_knowledge_gap_summary_id`` records the session
        as belonging to a knowledge-gap "Capture demo" action. When set, the
        knowledge-gap capture service uses the linkage to surface in-flight
        and ready states on the gap. Existing callers passing nothing get
        byte-identical behavior to today.
        """
        region = timezone_to_region(timezone_name, self.anchor.default_region)
        normalized_initial_url = self._normalize_initial_url(initial_url)
        browser_session = await self.anchor.create_session(
            region=region,
            initial_url=normalized_initial_url,
        )
        live_view_url = browser_session.live_view_url
        ws_endpoint = browser_session.cdp_url
        if not live_view_url or not ws_endpoint:
            try:
                await self.anchor.close_session(browser_session.id)
            except Exception:
                logger.warning("Failed to close Anchor Browser session %s", browser_session.id, exc_info=True)
            raise RuntimeError("Anchor Browser session did not include a live view URL or cdp URL.")

        # Store the CDP URL with the API key stripped so it can be
        # used by reconnect_session without persisting secrets.
        stripped_cdp_url = self._strip_cdp_api_key(ws_endpoint)

        recording_session = await self.session_repository.create_session(
            organization_id=organization_id,
            created_by_user_id=created_by_user_id,
            title=title.strip() if title and title.strip() else None,
            browserbase_session_id=browser_session.id,
            browserbase_region=region,
            live_view_url=live_view_url,
            cdp_url=stripped_cdp_url,
            linked_knowledge_gap_summary_id=link_to_knowledge_gap_summary_id,
        )

        try:
            await self.capture.start_capture(ws_endpoint, str(recording_session.id))
        except Exception as exc:
            await self.session_repository.update_session(
                recording_session.id,
                status="failed",
                error_message=str(exc),
            )
            try:
                await self.anchor.close_session(browser_session.id)
            except Exception:
                logger.warning("Failed to close Anchor Browser session %s", browser_session.id, exc_info=True)
            raise RuntimeError(f"Failed to start Anchor Browser capture: {exc}") from exc

        self.capture.register_on_disconnect(
            str(recording_session.id),
            self._make_on_disconnect_callback(),
        )

        updated_session = await self.session_repository.update_session(
            recording_session.id,
            status="active",
            error_message=None,
        )

        response_session = updated_session or recording_session
        self._set_fullscreen_live_view_url(response_session, ws_endpoint)
        return response_session

    # ------------------------------------------------------------------
    #  Abandoned-session handling
    # ------------------------------------------------------------------

    @staticmethod
    def _make_on_disconnect_callback():
        """Return a callback that marks a session as abandoned when its CDP connection drops,
        then schedules background video recovery so the Anchor recording is not lost."""

        async def _on_disconnect(session_id: str) -> None:
            from db.postgres.postgres_session import get_postgres_session

            async with get_postgres_session() as db_session:
                repo = DemoRecordingSessionRepository(db_session)
                recording_session = await repo.get_by_id(session_id)
                if not recording_session:
                    return
                if recording_session.status not in ("active", "launching"):
                    return
                logger.info(
                    "Marking demo studio session %s as abandoned (CDP disconnected)",
                    session_id,
                )
                await repo.update_session(
                    session_id,
                    status="abandoned",
                    completed_at=datetime.now(timezone.utc),
                )
                await db_session.commit()
                # NOTE: We intentionally do NOT close the Anchor browser session here.
                # Anchor enforces its own max_duration timeout, and attempting to close
                # it from the disconnect callback would race with stop_session() which
                # also calls anchor.close_session().  That race can cause stop_session
                # to fail and mark the session as "failed" instead of "processing".

            # Schedule background recovery of the Anchor video recording so it is
            # persisted in S3 / the organization video library even though the user
            # did not click "Stop".
            asyncio.create_task(
                DemoStudioSessionService._recover_abandoned_session_video(session_id)
            )

        return _on_disconnect

    async def _expire_stale_active_sessions(self) -> None:
        """Transition any sessions that have outlived the Anchor max-duration to 'abandoned'
        and schedule background video recovery for each.  Also fail-out any
        sessions stuck in 'processing' for too long."""
        buffer_minutes = 5
        max_age_minutes = anchor_session_max_duration_minutes() + buffer_minutes
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=max_age_minutes)
        stale_sessions = await self.session_repository.list_stale_active_sessions(cutoff)

        # Fail-out sessions stuck in 'processing' for more than 30 minutes.
        # This covers the rare edge case where the background finalization task
        # crashes without marking the session 'failed'.  Once failed, the user
        # can use the Retry button.
        try:
            await self._fail_stale_processing_sessions()
        except Exception:
            logger.warning("Failed to expire stale processing sessions", exc_info=True)
        just_expired_ids: set[str] = set()
        for stale in stale_sessions:
            # Re-read to avoid overwriting a concurrent stop_session / finalization.
            fresh = await self.session_repository.get_by_id(stale.id)
            if not fresh or fresh.status not in ("active", "launching"):
                continue
            logger.info(
                "Expiring stale demo studio session %s (created_at=%s)",
                stale.id,
                stale.created_at,
            )
            await self.session_repository.update_session(
                stale.id,
                status="abandoned",
                completed_at=datetime.now(timezone.utc),
            )
            stale_sid = str(stale.id)
            just_expired_ids.add(stale_sid)
            _recovery_in_progress.add(stale_sid)
            self.background_scheduler(
                self._recover_abandoned_session_video_with_own_db_session(stale_sid)
            )

        # Also attempt recovery for any previously-abandoned sessions that still
        # have no organization_video (e.g. earlier recovery attempts failed or
        # the feature was not yet deployed when they were abandoned).  Exclude
        # sessions we just expired above to avoid scheduling duplicate recovery.
        await self._recover_unfinalized_abandoned_sessions(exclude_ids=just_expired_ids)

    async def _recover_unfinalized_abandoned_sessions(
        self, *, exclude_ids: set[str] | None = None,
    ) -> None:
        """Find abandoned sessions that have a browserbase_session_id but no
        organization_video_id and schedule background recovery for each.

        *exclude_ids* allows the caller to skip sessions that already have a
        recovery task scheduled (e.g. sessions just expired by the stale-expiry
        loop) to avoid duplicate concurrent recoveries."""
        try:
            unfinalized = await self.session_repository.list_abandoned_without_video()
        except Exception:
            logger.warning("Failed to query unfinalized abandoned sessions", exc_info=True)
            return
        for session in unfinalized:
            sid = str(session.id)
            if exclude_ids and sid in exclude_ids:
                continue
            if sid in _recovery_in_progress:
                continue
            _recovery_in_progress.add(sid)
            logger.info(
                "Scheduling recovery for previously-abandoned session %s",
                session.id,
            )
            self.background_scheduler(
                self._recover_abandoned_session_video_with_own_db_session(sid)
            )

    async def _fail_stale_processing_sessions(self) -> None:
        """Transition sessions stuck in 'processing' for longer than 30 minutes
        to 'failed' so users can retry them.

        Finalization normally completes (or marks the session 'failed') within
        a few minutes.  A session that remains in 'processing' beyond the
        threshold almost certainly had its background task crash without
        updating the status."""
        processing_timeout_minutes = 30
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=processing_timeout_minutes)
        stale = await self.session_repository.list_stale_processing_sessions(cutoff)
        for session in stale:
            sid = str(session.id)
            if sid in _finalization_in_progress:
                logger.info(
                    "Skipping stale processing session %s — finalization still in flight",
                    session.id,
                )
                continue
            error_msg = (
                "Finalization timed out — the session was stuck in 'processing' "
                "for longer than expected. You can retry."
            )
            updated = await self.session_repository.fail_session_if_still_processing(
                session.id, error_msg,
            )
            if updated:
                logger.warning(
                    "Failing stale processing session %s (updated_at=%s)",
                    session.id,
                    session.updated_at,
                )

    async def _attach_live_view_variants(self, recording_session) -> None:
        external_session_id = getattr(recording_session, "browserbase_session_id", None)
        if not external_session_id:
            return

        try:
            anchor_session = await self.anchor.get_session(external_session_id)
        except Exception:
            logger.warning(
                "Failed to refresh Anchor Browser live view variants for %s",
                external_session_id,
                exc_info=True,
            )
            return

        self._set_fullscreen_live_view_url(recording_session, anchor_session.cdp_url)

    @staticmethod
    def _set_fullscreen_live_view_url(recording_session, cdp_url: str | None) -> None:
        setattr(
            recording_session,
            "fullscreen_live_view_url",
            build_fullscreen_live_view_url(cdp_url),
        )

    @staticmethod
    def _strip_cdp_api_key(cdp_url: str) -> str:
        """Remove the ``apiKey`` query parameter from a CDP websocket URL.

        The stripped URL is safe to persist in the database.  The key
        is re-injected at runtime by :meth:`_reconstruct_cdp_url`.
        """
        parsed = urlparse(cdp_url)
        params = parse_qs(parsed.query)
        params.pop("apiKey", None)
        return urlunparse(parsed._replace(query=urlencode(params, doseq=True)))

    @staticmethod
    def _reconstruct_cdp_url(stripped_cdp_url: str) -> str:
        """Re-inject the ``ANCHOR_API_KEY`` into a stripped CDP URL."""
        api_key = os.getenv("ANCHOR_API_KEY")
        if not api_key:
            raise RuntimeError("Missing ANCHOR_API_KEY environment variable.")
        parsed = urlparse(stripped_cdp_url)
        params = parse_qs(parsed.query)
        params["apiKey"] = [api_key]
        return urlunparse(parsed._replace(query=urlencode(params, doseq=True)))

    @staticmethod
    def _normalize_initial_url(initial_url: Optional[str]) -> Optional[str]:
        try:
            return normalize_public_browser_url(initial_url)
        except ValueError as exc:
            raise ValueError("Initial URL must be a valid public http or https URL.") from exc

    async def _resolve_recording_artifact(
        self,
        external_session_id: str,
        *,
        max_attempts: int = 15,
        interval_seconds: float = 1.0,
    ) -> AnchorRecording | None:
        """Poll Anchor for the primary recording and return the full metadata.

        Returns the complete :class:`AnchorRecording` (including ``file_link``,
        ``created_at``, and ``duration_ms``) so callers can both download the
        video and compute the Anchor video-timeline offset for accurate
        trimming.  Returns ``None`` when no primary recording surfaces within
        the poll budget.
        """
        for attempt in range(max_attempts):
            recordings = await self.anchor.list_recordings(external_session_id)
            primary = next(
                (recording for recording in recordings if recording.is_primary and recording.file_link),
                None,
            )
            if primary and primary.file_link:
                return primary

            if attempt < max_attempts - 1:
                await asyncio.sleep(interval_seconds)

        return None

    async def _download_remote_artifact(self, url: str) -> tuple[bytes, str]:
        async with httpx.AsyncClient(timeout=300.0, follow_redirects=True) as client:
            response = await client.get(url)
            response.raise_for_status()
        content_type = response.headers.get("content-type") or "video/mp4"
        return response.content, content_type

    async def _schedule_auto_segmentation(self, video_id: UUID, organization_id: UUID) -> None:
        from video_segmentation.segmentation_step_functions_client import (
            STEP_FUNCTIONS_ENABLED,
            start_segmentation_execution,
        )

        if STEP_FUNCTIONS_ENABLED:
            try:
                sfn_config = {
                    "min_segment_duration": 6,
                    "max_segment_duration": 15,
                    "target_segment_duration": 13,
                    "generate_thumbnails": True,
                    "custom_instructions": None,
                    "metadata_instructions": None,
                }
                execution_arn = await asyncio.to_thread(
                    start_segmentation_execution,
                    organization_id=str(organization_id),
                    video_id=str(video_id),
                    config=sfn_config,
                )
                logger.info(
                    "[DEMO_STUDIO] Started SFN segmentation execution: %s (video=%s)",
                    execution_arn, video_id,
                )
                return
            except Exception as sfn_exc:
                logger.error(
                    "[DEMO_STUDIO] Failed to start SFN execution, falling back to background task: %s",
                    sfn_exc,
                )

        from voice_pipeline.videos_router import _background_auto_segment

        async def _runner() -> None:
            await _background_auto_segment(
                video_id=video_id,
                organization_id=organization_id,
                min_segment_duration=6,
                max_segment_duration=15,
                target_segment_duration=13,
                generate_thumbnails=True,
                custom_instructions=None,
                metadata_instructions=None,
            )

        asyncio.create_task(_runner())

    def _build_video_storage_path(self, recording_session) -> str:
        return (
            "demo_studio_recordings/"
            f"{recording_session.organization_id}/{recording_session.id}/recording.mp4"
        )

    def _build_action_timeline_storage_path(self, recording_session) -> str:
        return (
            "demo_studio_action_timelines/"
            f"{recording_session.organization_id}/{recording_session.id}/events.json"
        )

    async def _upload_session_recording(
        self,
        recording_session,
        remote_video_url: str,
        *,
        keep_ranges_ms: list[dict[str, int | None]] | None = None,
        action_events: list[dict] | None = None,
    ) -> tuple[str, str, int, str]:
        video_bytes, content_type = await self.video_fetcher(remote_video_url)

        # Trim first (cut out paused sections / pre-narration), then mux audio.
        # This ordering ensures the audio offset is zero after trimming because
        # the trim already aligned the video to the narration start.
        if keep_ranges_ms:
            try:
                video_bytes, content_type = await self.media_trimmer(
                    video_bytes=video_bytes,
                    video_content_type=content_type,
                    keep_ranges_ms=keep_ranges_ms,
                )
            except Exception:
                logger.warning(
                    "Failed to trim demo studio recording %s; falling back to untrimmed asset",
                    recording_session.id,
                    exc_info=True,
                )
                # Reset so downstream consumers (audio offset, action timeline,
                # video metadata) all fall back to untrimmed behaviour.
                keep_ranges_ms.clear()

        if recording_session.raw_audio_path:
            try:
                # Use concatenated audio segments when available, falling back
                # to raw_audio_path for legacy single-segment sessions.
                audio_result = await self._concatenate_audio_segments(recording_session)
                if audio_result:
                    audio_bytes, audio_content_type = audio_result
                    # After trimming, audio offset is 0 because the trim already
                    # removed the pre-narration segment.
                    audio_offset = 0 if keep_ranges_ms else self._narration_offset_ms(recording_session)
                    video_bytes, content_type = await self.media_muxer(
                        video_bytes=video_bytes,
                        video_content_type=content_type,
                        audio_bytes=audio_bytes,
                        audio_content_type=audio_content_type,
                        audio_offset_ms=audio_offset,
                    )
            except Exception:
                logger.warning(
                    "Failed to mux narration onto demo studio recording %s; falling back to video-only asset",
                    recording_session.id,
                    exc_info=True,
                )

        if action_events and demo_studio_cursor_overlay_enabled():
            try:
                video_bytes, content_type = await self.cursor_overlay_renderer(
                    video_bytes=video_bytes,
                    video_content_type=content_type,
                    action_events=action_events,
                )
            except Exception:
                logger.warning(
                    "Failed to overlay cursor on demo studio recording %s; falling back to plain video asset",
                    recording_session.id,
                    exc_info=True,
                )

        storage_path = self._build_video_storage_path(recording_session)
        public_url = await self.storage.upload_bytes(
            "hobbes-storage",
            storage_path,
            video_bytes,
            content_type=content_type,
        )
        return storage_path, public_url, len(video_bytes), content_type

    @staticmethod
    def _suffix_for_content_type(content_type: str, default_suffix: str) -> str:
        normalized = (content_type or "").lower()
        if "mp4" in normalized:
            return ".mp4"
        if "webm" in normalized:
            return ".webm"
        if "mpeg" in normalized or "mp3" in normalized:
            return ".mp3"
        if "wav" in normalized:
            return ".wav"
        if "ogg" in normalized:
            return ".ogg"
        if "m4a" in normalized or "mp4a" in normalized:
            return ".m4a"
        return default_suffix

    async def _mux_video_with_audio(
        self,
        *,
        video_bytes: bytes,
        video_content_type: str,
        audio_bytes: bytes,
        audio_content_type: str,
        audio_offset_ms: int,
    ) -> tuple[bytes, str]:
        ffmpeg_path = shutil.which("ffmpeg")
        if not ffmpeg_path:
            raise RuntimeError("ffmpeg is not installed")

        temp_dir = tempfile.mkdtemp(prefix="demo_studio_mux_")
        try:
            video_path = Path(temp_dir) / f"video{self._suffix_for_content_type(video_content_type, '.mp4')}"
            audio_path = Path(temp_dir) / f"audio{self._suffix_for_content_type(audio_content_type, '.webm')}"
            output_path = Path(temp_dir) / "output.mp4"

            video_path.write_bytes(video_bytes)
            audio_path.write_bytes(audio_bytes)

            cmd = [
                ffmpeg_path,
                "-y",
                "-i",
                str(video_path),
            ]
            if audio_offset_ms and audio_offset_ms > 0:
                cmd.extend(["-itsoffset", f"{audio_offset_ms / 1000.0:.3f}"])
            cmd.extend(
                [
                    "-i",
                    str(audio_path),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "fast",
                    "-crf",
                    "23",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "128k",
                    "-shortest",
                    "-movflags",
                    "+faststart",
                    str(output_path),
                ]
            )

            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=600)
            if process.returncode != 0:
                error_output = (stderr or stdout).decode(errors="ignore")
                raise RuntimeError(f"ffmpeg mux failed: {error_output}")
            if not output_path.exists():
                raise RuntimeError("ffmpeg did not create an output file")

            return output_path.read_bytes(), "video/mp4"
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    async def _concatenate_audio_segments(
        self,
        recording_session,
    ) -> tuple[bytes, str] | None:
        """Download and concatenate all audio segments into a single audio blob.

        Falls back to ``raw_audio_path`` when no multi-segment metadata is
        stored — fully backward compatible with sessions created before
        multi-segment support was added.

        Returns ``(audio_bytes, content_type)`` or ``None`` if no audio is
        available.
        """
        controls = self._recording_controls(recording_session)
        segments = controls.get("audio_segments", [])

        if not segments:
            # No segment metadata — fall back to raw_audio_path (legacy path)
            if not recording_session.raw_audio_path:
                return None
            audio_bytes, audio_ct = await self.audio_fetcher(recording_session.raw_audio_path)
            return audio_bytes, audio_ct

        if len(segments) == 1:
            # Single segment — just download it directly
            url = segments[0].get("url")
            if not url:
                return None
            audio_bytes, audio_ct = await self.audio_fetcher(url)
            return audio_bytes, audio_ct

        # Multiple segments — download all and concatenate with ffmpeg
        ffmpeg_path = shutil.which("ffmpeg")
        if not ffmpeg_path:
            raise RuntimeError("ffmpeg is not installed")

        sorted_segments = sorted(segments, key=lambda s: s.get("segment_index", 0))

        temp_dir = tempfile.mkdtemp(prefix="demo_studio_audio_concat_")
        try:
            segment_paths: list[Path] = []
            for seg in sorted_segments:
                url = seg.get("url")
                if not url:
                    continue
                try:
                    seg_bytes, _ = await self.audio_fetcher(url)
                    seg_path = Path(temp_dir) / f"segment_{seg.get('segment_index', 0)}.webm"
                    seg_path.write_bytes(seg_bytes)
                    segment_paths.append(seg_path)
                except Exception:
                    logger.warning(
                        "Failed to download audio segment %s for session %s; skipping",
                        seg.get("segment_index"),
                        getattr(recording_session, "id", "?"),
                        exc_info=True,
                    )

            if not segment_paths:
                return None

            if len(segment_paths) == 1:
                return segment_paths[0].read_bytes(), "audio/webm"

            # Build ffmpeg concat file
            concat_list_path = Path(temp_dir) / "concat.txt"
            with open(concat_list_path, "w") as f:
                for seg_path in segment_paths:
                    # ffmpeg concat demuxer requires forward slashes and escaping
                    escaped = str(seg_path).replace("\\", "/").replace("'", "'\\''")
                    f.write(f"file '{escaped}'\n")

            output_path = Path(temp_dir) / "concatenated.webm"
            cmd = [
                ffmpeg_path, "-y",
                "-f", "concat",
                "-safe", "0",
                "-i", str(concat_list_path),
                "-c", "copy",
                str(output_path),
            ]

            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=300)
            if process.returncode != 0:
                error_output = (stderr or stdout).decode(errors="ignore")
                raise RuntimeError(f"ffmpeg audio concat failed: {error_output}")
            if not output_path.exists():
                raise RuntimeError("ffmpeg did not create concatenated audio file")

            return output_path.read_bytes(), "audio/webm"
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    # Upper bound on the narration offset.  narration_start_ms represents
    # time since session creation (created_at), which closely matches the
    # Anchor video timeline (the recording starts when the Anchor session
    # is created, just before created_at).  Capping prevents an
    # unreasonably large trim/offset for very long idle sessions.
    _MAX_NARRATION_OFFSET_MS = 600_000  # 10 minutes

    @staticmethod
    def _narration_offset_ms(recording_session) -> int:
        """Return ms from the start of the Anchor video to narration start.

        The Anchor recording begins at approximately ``created_at``.
        ``narration_start_ms`` is also relative to ``created_at``, so it
        directly gives us the position in the video where narration begins.

        Previously this method subtracted ``visible_start_ms`` (the time
        the live-view iframe loaded on the frontend), but that is wrong:
        the Anchor video starts recording well before the frontend iframe
        loads, so subtracting ``visible_start_ms`` produced an offset that
        was too small, causing the audio to lag behind the video by
        roughly ``visible_start_ms`` (typically 5-15 s).
        """
        narration_start_ms = getattr(recording_session, "narration_start_ms", None)
        if narration_start_ms is None:
            return 0
        raw_offset = max(0, int(narration_start_ms))
        if raw_offset > DemoStudioSessionService._MAX_NARRATION_OFFSET_MS:
            logger.warning(
                "narration_start_ms=%dms exceeds cap for session %s; "
                "capping narration offset to %dms",
                raw_offset,
                getattr(recording_session, "id", "?"),
                DemoStudioSessionService._MAX_NARRATION_OFFSET_MS,
            )
            return DemoStudioSessionService._MAX_NARRATION_OFFSET_MS
        return raw_offset

    def _trim_start_ms(self, recording_session) -> int:
        if not getattr(recording_session, "raw_audio_path", None):
            return 0
        narration_start_ms = getattr(recording_session, "narration_start_ms", None)
        if narration_start_ms is None:
            return 0
        return max(0, int(narration_start_ms))

    # ------------------------------------------------------------------
    #  Anchor video timeline calibration
    # ------------------------------------------------------------------

    # Upper bound on the computed Anchor boot offset.  Real-world boot
    # delays are a few seconds; anything much larger indicates clock skew
    # or a misinterpretation of Anchor's metadata fields.  Clamping prevents
    # pathological trim offsets that would destroy the recording.
    _MAX_ANCHOR_OFFSET_MS = 120_000  # 2 minutes

    # Tolerance for cross-checking the two independent offset computations.
    # Normal drift between them is sub-second; anything over 2s indicates
    # that one of the signals may be wrong.
    _ANCHOR_OFFSET_CROSS_CHECK_TOLERANCE_MS = 2_000

    def _compute_anchor_offset_ms(
        self,
        recording_session,
        anchor_recording: "AnchorRecording | None",
    ) -> int:
        """Return ms between Anchor's video timeline 0 and ``session.created_at``.

        Anchor's managed browser takes a few seconds to boot before video
        capture begins, so the first frame of the Anchor video does not
        correspond to the moment our DB row is created.  Subtracting this
        offset from session-relative timings converts them to Anchor-video-
        relative timings for accurate ffmpeg trimming.

        Two independent computations are attempted, in priority order:

        1. ``offset_A`` — derived purely from Anchor metadata:
           ``(anchor.created_at - duration_ms) - session.created_at``.
           ``anchor.created_at`` is the moment the recording *file* was
           finalized (verified empirically); subtracting ``duration_ms``
           gives the wall-clock moment video capture actually began.

        2. ``offset_B`` — derived from our own ``recording_end_ms`` and
           Anchor's ``duration_ms``: ``recording_end_ms - duration_ms``.
           Only available for stopped sessions that recorded a stop click.

        When both are computable, they are expected to agree within
        ``_ANCHOR_OFFSET_CROSS_CHECK_TOLERANCE_MS``; disagreement logs a
        warning.  ``offset_A`` wins in disagreement because it is derived
        purely from Anchor's own signals.  Returns ``0`` when neither can
        be computed — safely reproducing pre-fix behaviour.
        """
        offset_a: int | None = None
        offset_b: int | None = None

        anchor_created_at = getattr(anchor_recording, "created_at", None) if anchor_recording else None
        anchor_duration_ms = getattr(anchor_recording, "duration_ms", None) if anchor_recording else None
        session_created_at = getattr(recording_session, "created_at", None)

        # offset_A: (anchor.created_at - duration) - session.created_at
        if (
            anchor_created_at is not None
            and anchor_duration_ms is not None
            and session_created_at is not None
        ):
            try:
                # Normalize tz-naive session timestamps to UTC so subtraction
                # against Anchor's tz-aware timestamps does not raise.
                session_start = session_created_at
                if session_start.tzinfo is None:
                    session_start = session_start.replace(tzinfo=timezone.utc)
                recording_start_wall_clock = anchor_created_at - timedelta(
                    milliseconds=int(anchor_duration_ms)
                )
                raw_offset_ms = int(
                    (recording_start_wall_clock - session_start).total_seconds() * 1000
                )
                offset_a = max(0, min(raw_offset_ms, self._MAX_ANCHOR_OFFSET_MS))
            except (TypeError, ValueError, OverflowError):
                # Defensive: bad timestamps should not crash finalization.
                offset_a = None

        # offset_B: recording_end_ms - duration_ms
        controls = self._recording_controls(recording_session)
        recording_end_ms = controls.get("recording_end_ms") if controls else None
        if (
            recording_end_ms is not None
            and anchor_duration_ms is not None
        ):
            try:
                raw_offset_ms = int(recording_end_ms) - int(anchor_duration_ms)
                offset_b = max(0, min(raw_offset_ms, self._MAX_ANCHOR_OFFSET_MS))
            except (TypeError, ValueError):
                offset_b = None

        # Decision tree — see docstring.
        chosen: int
        path: str
        drift_ms: int | None = None
        if offset_a is not None and offset_b is not None:
            drift_ms = abs(offset_a - offset_b)
            if drift_ms > self._ANCHOR_OFFSET_CROSS_CHECK_TOLERANCE_MS:
                logger.warning(
                    "[FINALIZE] Anchor offset cross-check drift for session %s: "
                    "offset_A=%dms, offset_B=%dms, drift=%dms — using offset_A",
                    getattr(recording_session, "id", "?"),
                    offset_a,
                    offset_b,
                    drift_ms,
                )
            chosen = offset_a
            path = "offset_A"
        elif offset_a is not None:
            chosen = offset_a
            path = "offset_A"
        elif offset_b is not None:
            chosen = offset_b
            path = "offset_B"
        else:
            chosen = 0
            path = "none"

        logger.info(
            "[FINALIZE] Anchor offset for session %s: %dms (path=%s, "
            "offset_A=%s, offset_B=%s, drift=%s, anchor_created_at=%s, "
            "anchor_duration_ms=%s, session_created_at=%s, recording_end_ms=%s)",
            getattr(recording_session, "id", "?"),
            chosen,
            path,
            offset_a,
            offset_b,
            drift_ms,
            anchor_created_at,
            anchor_duration_ms,
            session_created_at,
            recording_end_ms,
        )
        return chosen

    @staticmethod
    def _shift_keep_ranges_ms(
        keep_ranges_ms: list[dict[str, int | None]],
        offset_ms: int,
    ) -> list[dict[str, int | None]]:
        """Subtract ``offset_ms`` from every boundary in ``keep_ranges_ms``.

        Semantics:
          - ``start_ms`` is floored at 0.
          - Ranges that fully collapse (``end_ms`` becomes ``<= 0`` or
            ``<= start_ms``) are dropped.
          - ``end_ms=None`` (meaning EOF) is preserved.
          - When ``offset_ms <= 0`` or the input is empty, the original
            list is returned unchanged — no allocation on the happy path.

        Used to convert session-timebase keep ranges into Anchor-video-
        timebase keep ranges before feeding them to ffmpeg.
        """
        if offset_ms <= 0 or not keep_ranges_ms:
            return keep_ranges_ms

        shifted: list[dict[str, int | None]] = []
        for r in keep_ranges_ms:
            raw_start = r.get("start_ms", 0)
            try:
                start = max(0, int(raw_start) - offset_ms)
            except (TypeError, ValueError):
                # Bad range entry — skip defensively rather than crash finalize.
                continue
            end_raw = r.get("end_ms")
            if end_raw is None:
                shifted.append({"start_ms": start, "end_ms": None})
                continue
            try:
                end = int(end_raw) - offset_ms
            except (TypeError, ValueError):
                continue
            if end <= 0 or end <= start:
                # Range collapsed to nothing after shifting — drop it.
                continue
            shifted.append({"start_ms": start, "end_ms": end})
        return shifted

    # ------------------------------------------------------------------
    #  Pause-aware helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _session_elapsed_ms(recording_session) -> int:
        """Return milliseconds elapsed since the session was created."""
        created_at = getattr(recording_session, "created_at", None)
        if not created_at:
            return 0
        delta = datetime.now(timezone.utc) - created_at
        return max(0, int(delta.total_seconds() * 1000))

    def _resolve_elapsed_ms(
        self, recording_session, client_elapsed_ms: int | None,
    ) -> int:
        """Return the best elapsed-ms value for a timed action.

        Always prefers *client_elapsed_ms* when present and non-negative —
        the client timestamp is captured at the exact moment the user clicks,
        so it is more accurate than the server value which includes network
        and upload latency.  Falls back to server time when absent.
        """
        server_ms = self._session_elapsed_ms(recording_session)
        if client_elapsed_ms is not None and client_elapsed_ms >= 0:
            delta = abs(client_elapsed_ms - server_ms)
            if delta > 5000:
                logger.info(
                    "client_elapsed_ms=%d vs server=%d (delta=%dms)",
                    client_elapsed_ms, server_ms, delta,
                )
            return client_elapsed_ms
        return server_ms

    @staticmethod
    def _recording_controls(recording_session) -> dict:
        """Read the ``recording_controls`` dict from ``planned_walkthrough_json``."""
        pwj = getattr(recording_session, "planned_walkthrough_json", None) or {}
        return pwj.get("recording_controls", {})

    @classmethod
    def _pause_intervals_ms(
        cls,
        recording_session,
        *,
        close_active: bool = False,
    ) -> list[dict[str, int]]:
        """Return validated pause intervals, optionally closing an active pause.

        Each interval is ``{"start_ms": int, "end_ms": int}`` with
        ``start_ms < end_ms``.  Invalid entries are silently skipped.
        """
        controls = cls._recording_controls(recording_session)
        raw_intervals = list(controls.get("pause_intervals_ms", []))

        if close_active:
            active_start = controls.get("active_pause_start_ms")
            if active_start is not None:
                elapsed = cls._session_elapsed_ms(recording_session)
                raw_intervals.append({"start_ms": int(active_start), "end_ms": elapsed})

        validated: list[dict[str, int]] = []
        for interval in raw_intervals:
            try:
                start = int(interval["start_ms"])
                end = int(interval["end_ms"])
            except (KeyError, TypeError, ValueError):
                continue
            if start < end:
                validated.append({"start_ms": start, "end_ms": end})

        validated.sort(key=lambda i: i["start_ms"])
        return validated

    @staticmethod
    def _recording_timeline_offset_ms(
        session_relative_ms: int,
        pause_intervals: list[dict[str, int]],
    ) -> int:
        """Convert a session-relative timestamp (ms since session creation)
        to recording-timeline ms by subtracting paused durations that
        occurred before *session_relative_ms*."""
        total_paused = 0
        for interval in pause_intervals:
            if interval["start_ms"] >= session_relative_ms:
                break
            end = min(interval["end_ms"], session_relative_ms)
            total_paused += end - interval["start_ms"]
        return max(0, session_relative_ms - total_paused)

    @classmethod
    def _keep_ranges_ms(
        cls,
        recording_session,
        *,
        trim_start_ms: int = 0,
    ) -> list[dict[str, int | None]]:
        """Convert pause intervals into ``keep`` ranges for ffmpeg trimming.

        Each range is ``{"start_ms": int, "end_ms": int | None}`` where
        ``end_ms=None`` means "until end of file".  The first range starts
        at *trim_start_ms* (the narration-start trim offset).

        When ``recording_end_ms`` is present in recording controls, the last
        range is bounded to that value instead of extending to EOF.

        When there are no pause intervals, returns a single range starting
        at *trim_start_ms* (matching the old trim-start-only behaviour).
        """
        controls = cls._recording_controls(recording_session)
        recording_end_ms = controls.get("recording_end_ms") if controls else None
        pause_intervals = cls._pause_intervals_ms(recording_session)

        # No-pause path
        if not pause_intervals:
            if trim_start_ms <= 0 and recording_end_ms is None:
                return []
            if recording_end_ms is not None and trim_start_ms >= recording_end_ms:
                return []
            return [{"start_ms": trim_start_ms, "end_ms": recording_end_ms}]

        # Build keep ranges: gaps between pauses (and before/after them)
        keep_ranges: list[dict[str, int | None]] = []
        cursor = trim_start_ms

        for interval in pause_intervals:
            if interval["end_ms"] <= cursor:
                # Pause ended before our cursor — skip
                continue
            if interval["start_ms"] > cursor:
                keep_ranges.append({"start_ms": cursor, "end_ms": interval["start_ms"]})
            cursor = max(cursor, interval["end_ms"])

        # Final range from last pause end to recording_end_ms (or EOF)
        end_ms = recording_end_ms  # None if not set (backward compat)
        if end_ms is None or cursor < end_ms:
            keep_ranges.append({"start_ms": cursor, "end_ms": end_ms})

        return keep_ranges

    async def _trim_video_ranges(
        self,
        *,
        video_bytes: bytes,
        video_content_type: str,
        keep_ranges_ms: list[dict[str, int | None]],
    ) -> tuple[bytes, str]:
        """Trim a video to only the specified keep ranges using ffmpeg
        ``filter_complex`` with concat.

        *keep_ranges_ms* is a list of ``{"start_ms": int, "end_ms": int | None}``
        dicts.  ``end_ms=None`` means "until end of file".  An empty list
        means "keep everything" (no-op).

        Backwards-compatible: a single range ``[{"start_ms": X, "end_ms": None}]``
        is equivalent to the old ``trim_start_ms=X`` behaviour.
        """
        if not keep_ranges_ms:
            return video_bytes, video_content_type

        # Single range with no end — simple trim-start (fast path)
        if (
            len(keep_ranges_ms) == 1
            and keep_ranges_ms[0].get("end_ms") is None
            and keep_ranges_ms[0]["start_ms"] <= 0
        ):
            return video_bytes, video_content_type

        ffmpeg_path = shutil.which("ffmpeg")
        if not ffmpeg_path:
            raise RuntimeError("ffmpeg is not installed")

        temp_dir = tempfile.mkdtemp(prefix="demo_studio_trim_")
        try:
            video_path = Path(temp_dir) / f"video{self._suffix_for_content_type(video_content_type, '.mp4')}"
            output_path = Path(temp_dir) / "output.mp4"
            video_path.write_bytes(video_bytes)

            # Single range with no end — simple seek-based trim
            if len(keep_ranges_ms) == 1 and keep_ranges_ms[0].get("end_ms") is None:
                start_s = keep_ranges_ms[0]["start_ms"] / 1000.0
                cmd = [
                    ffmpeg_path, "-y",
                    "-ss", f"{start_s:.3f}",
                    "-i", str(video_path),
                    "-c:v", "libx264", "-preset", "fast", "-crf", "23",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart",
                    str(output_path),
                ]
            else:
                # Multi-range: build video-only filter_complex with trim+concat.
                # Audio is not included because we trim BEFORE muxing narration
                # — the raw Anchor video has no audio stream.
                filter_parts: list[str] = []
                segment_labels: list[str] = []

                for idx, rng in enumerate(keep_ranges_ms):
                    start_s = rng["start_ms"] / 1000.0
                    end_s = rng["end_ms"] / 1000.0 if rng.get("end_ms") is not None else None

                    v_label = f"v{idx}"

                    if end_s is not None:
                        filter_parts.append(
                            f"[0:v]trim=start={start_s:.3f}:end={end_s:.3f},setpts=PTS-STARTPTS[{v_label}]"
                        )
                    else:
                        filter_parts.append(
                            f"[0:v]trim=start={start_s:.3f},setpts=PTS-STARTPTS[{v_label}]"
                        )

                    segment_labels.append(f"[{v_label}]")

                n = len(keep_ranges_ms)
                concat_inputs = "".join(segment_labels)
                filter_parts.append(
                    f"{concat_inputs}concat=n={n}:v=1:a=0[outv]"
                )
                filter_complex = ";".join(filter_parts)

                cmd = [
                    ffmpeg_path, "-y",
                    "-i", str(video_path),
                    "-filter_complex", filter_complex,
                    "-map", "[outv]",
                    "-c:v", "libx264", "-preset", "fast", "-crf", "23",
                    "-an",
                    "-movflags", "+faststart",
                    str(output_path),
                ]

            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=600)
            if process.returncode != 0:
                error_output = (stderr or stdout).decode(errors="ignore")
                raise RuntimeError(f"ffmpeg trim failed: {error_output}")
            if not output_path.exists():
                raise RuntimeError("ffmpeg did not create a trimmed output file")

            return output_path.read_bytes(), "video/mp4"
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    async def _probe_video(self, video_path: Path) -> tuple[int, int]:
        ffprobe_path = shutil.which("ffprobe")
        if not ffprobe_path:
            raise RuntimeError("ffprobe is not installed")

        process = await asyncio.create_subprocess_exec(
            ffprobe_path,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(video_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
        if process.returncode != 0:
            error_output = (stderr or stdout).decode(errors="ignore")
            raise RuntimeError(f"ffprobe failed: {error_output}")

        payload = json.loads(stdout.decode("utf-8"))
        streams = payload.get("streams") or []
        if not streams:
            raise RuntimeError("ffprobe returned no video streams")
        stream = streams[0]
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
        if width <= 0 or height <= 0:
            raise RuntimeError("ffprobe returned invalid video dimensions")
        return width, height

    @staticmethod
    def _map_cursor_coordinates(
        *,
        client_x: float,
        client_y: float,
        viewport_width: float,
        viewport_height: float,
        width: int,
        height: int,
    ) -> tuple[float, float]:
        width_scale = width / viewport_width
        rendered_height = viewport_height * width_scale
        top_inset = height - rendered_height

        if abs((viewport_width * width_scale) - width) <= 2.0:
            mapped_x = client_x * width_scale
            if top_inset >= 0:
                mapped_y = top_inset + (client_y * width_scale)
            else:
                mapped_y = client_y * width_scale
        elif 0 <= top_inset <= max(160.0, height * 0.2):
            mapped_x = client_x * width_scale
            mapped_y = top_inset + (client_y * width_scale)
        else:
            scale = min(width / viewport_width, height / viewport_height)
            offset_x = (width - (viewport_width * scale)) / 2.0
            offset_y = (height - (viewport_height * scale)) / 2.0
            mapped_x = offset_x + (client_x * scale)
            mapped_y = offset_y + (client_y * scale)

        clamped_x = max(0.0, min(width - 1.0, mapped_x))
        clamped_y = max(0.0, min(height - 1.0, mapped_y))
        return clamped_x, clamped_y

    @staticmethod
    def _extract_cursor_events(action_events: list[dict], *, width: int, height: int) -> list[dict]:
        keyframes: list[dict] = []

        for event in action_events:
            event_type = event.get("event_type")
            if event_type not in {"mousemove", "click"}:
                continue

            event_data = event.get("event_data") or {}
            coordinates = event_data.get("coordinates") or {}
            viewport = event_data.get("viewport") or {}

            client_x = coordinates.get("clientX")
            client_y = coordinates.get("clientY")
            if client_x is None or client_y is None:
                continue

            try:
                client_x = float(client_x)
                client_y = float(client_y)
            except (TypeError, ValueError):
                continue

            viewport_width = viewport.get("width") or width
            viewport_height = viewport.get("height") or height
            try:
                viewport_width = max(float(viewport_width), 1.0)
                viewport_height = max(float(viewport_height), 1.0)
            except (TypeError, ValueError):
                viewport_width = float(width)
                viewport_height = float(height)

            time_ms = event.get("relative_ms")
            if time_ms is None:
                time_ms = event.get("ms_since_start")
            try:
                time_seconds = max(float(time_ms) / 1000.0, 0.0)
            except (TypeError, ValueError):
                continue

            pointer_x, pointer_y = DemoStudioSessionService._map_cursor_coordinates(
                client_x=client_x,
                client_y=client_y,
                viewport_width=viewport_width,
                viewport_height=viewport_height,
                width=width,
                height=height,
            )

            point = {
                "time_seconds": time_seconds,
                "x": pointer_x,
                "y": pointer_y,
            }
            keyframes.append(point)

        keyframes.sort(key=lambda item: item["time_seconds"])
        return keyframes

    async def _wait_for_narration_audio_path(
        self,
        recording_session,
        *,
        max_wait_seconds: float = 60.0,
        poll_interval_seconds: float = 0.5,
    ):
        if recording_session.narration_start_ms is None or recording_session.raw_audio_path:
            return recording_session

        current_session = recording_session
        max_attempts = max(1, int(math.ceil(max_wait_seconds / poll_interval_seconds)))

        for _ in range(max_attempts):
            await asyncio.sleep(poll_interval_seconds)
            refreshed_session = await self.session_repository.get_by_id(recording_session.id)
            if refreshed_session is not None:
                current_session = refreshed_session
            if current_session.raw_audio_path:
                break

        if not current_session.raw_audio_path and recording_session.narration_start_ms is not None:
            logger.warning(
                "Timed out waiting for narration audio path on session %s after %.1fs",
                recording_session.id,
                max_wait_seconds,
            )

        return current_session

    async def _overlay_cursor_on_video(
        self,
        *,
        video_bytes: bytes,
        video_content_type: str,
        action_events: list[dict],
    ) -> tuple[bytes, str]:
        if not action_events:
            return video_bytes, video_content_type

        ffmpeg_path = shutil.which("ffmpeg")
        if not ffmpeg_path:
            raise RuntimeError("ffmpeg is not installed")

        temp_dir = tempfile.mkdtemp(prefix="demo_studio_cursor_")
        try:
            video_path = Path(temp_dir) / f"video{self._suffix_for_content_type(video_content_type, '.mp4')}"
            output_path = Path(temp_dir) / "output.mp4"
            video_path.write_bytes(video_bytes)

            width, height = await self._probe_video(video_path)
            keyframes = self._extract_cursor_events(action_events, width=width, height=height)
            if not keyframes:
                return video_bytes, video_content_type

            overlay_fps = 12
            max_time_seconds = max((frame["time_seconds"] for frame in keyframes), default=0.0)
            duration_seconds = max_time_seconds + 0.5
            total_frames = max(1, int(math.ceil(duration_seconds * overlay_fps)))

            process = await asyncio.create_subprocess_exec(
                ffmpeg_path,
                "-y",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgba",
                "-s",
                f"{width}x{height}",
                "-r",
                str(overlay_fps),
                "-i",
                "pipe:0",
                "-i",
                str(video_path),
                "-filter_complex",
                "[1:v][0:v]overlay=0:0:format=auto:eof_action=pass[v]",
                "-map",
                "[v]",
                "-map",
                "1:a?",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "23",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                str(output_path),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            if process.stdin is None:
                raise RuntimeError("ffmpeg stdin is unavailable")

            keyframe_index = 0
            cursor_visible = False
            current_x = 0.0
            current_y = 0.0

            for frame_index in range(total_frames):
                frame_time = frame_index / overlay_fps

                while keyframe_index + 1 < len(keyframes) and keyframes[keyframe_index + 1]["time_seconds"] <= frame_time:
                    keyframe_index += 1

                current_frame = keyframes[keyframe_index]
                next_frame = keyframes[keyframe_index + 1] if keyframe_index + 1 < len(keyframes) else None

                if frame_time >= current_frame["time_seconds"]:
                    cursor_visible = True
                    if next_frame and next_frame["time_seconds"] > current_frame["time_seconds"] and frame_time <= next_frame["time_seconds"]:
                        progress = (
                            (frame_time - current_frame["time_seconds"]) /
                            (next_frame["time_seconds"] - current_frame["time_seconds"])
                        )
                        current_x = current_frame["x"] + ((next_frame["x"] - current_frame["x"]) * progress)
                        current_y = current_frame["y"] + ((next_frame["y"] - current_frame["y"]) * progress)
                    else:
                        current_x = current_frame["x"]
                        current_y = current_frame["y"]

                frame = Image.new("RGBA", (width, height), (0, 0, 0, 0))
                draw = ImageDraw.Draw(frame, "RGBA")

                if cursor_visible:
                    shadow_offset = 2
                    shadow_radius = 10
                    cursor_radius = 7
                    draw.ellipse(
                        (
                            current_x - shadow_radius + shadow_offset,
                            current_y - shadow_radius + shadow_offset,
                            current_x + shadow_radius + shadow_offset,
                            current_y + shadow_radius + shadow_offset,
                        ),
                        fill=(0, 0, 0, 70),
                    )
                    draw.ellipse(
                        (
                            current_x - cursor_radius,
                            current_y - cursor_radius,
                            current_x + cursor_radius,
                            current_y + cursor_radius,
                        ),
                        fill=(255, 255, 255, 235),
                        outline=(24, 24, 24, 220),
                        width=2,
                    )

                process.stdin.write(frame.tobytes())
                await process.stdin.drain()

            process.stdin.close()
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=600)
            if process.returncode != 0:
                error_output = (stderr or stdout).decode(errors="ignore")
                raise RuntimeError(f"ffmpeg cursor overlay failed: {error_output}")
            if not output_path.exists():
                raise RuntimeError("ffmpeg did not create a cursor-overlay output file")

            return output_path.read_bytes(), "video/mp4"
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    @staticmethod
    def _trim_action_events(
        raw_events: list[dict],
        *,
        keep_ranges_ms: list[dict[str, int | None]] | None = None,
    ) -> list[dict]:
        if not keep_ranges_ms:
            return list(raw_events)

        trimmed_events: list[dict] = []
        for event in raw_events:
            relative_ms = event.get("relative_ms")
            if relative_ms is None:
                relative_ms = event.get("ms_since_start")
            if relative_ms is None:
                continue
            try:
                event_ms = int(relative_ms)
            except (TypeError, ValueError):
                continue

            # Check which keep range (if any) this event falls into.
            # Events outside all keep ranges are dropped.
            accumulated_offset = 0
            matched = False
            for rng in keep_ranges_ms:
                start = rng["start_ms"]
                end = rng.get("end_ms")

                if event_ms < start:
                    # Event is before this range — dropped
                    break

                range_end = end if end is not None else float("inf")
                if event_ms <= range_end:
                    # Event falls inside this keep range
                    rebased_ms = event_ms - start + accumulated_offset
                    trimmed_event = dict(event)
                    if "relative_ms" in trimmed_event:
                        trimmed_event["relative_ms"] = rebased_ms
                    if "ms_since_start" in trimmed_event:
                        trimmed_event["ms_since_start"] = rebased_ms
                    trimmed_events.append(trimmed_event)
                    matched = True
                    break

                # Event is after this range — accumulate this range's duration
                range_duration = (end - start) if end is not None else 0
                accumulated_offset += range_duration

        return trimmed_events

    async def _upload_action_timeline(
        self,
        recording_session,
        raw_events: list[dict],
        *,
        keep_ranges_ms: list[dict[str, int | None]] | None = None,
    ) -> str | None:
        trimmed_events = self._trim_action_events(raw_events, keep_ranges_ms=keep_ranges_ms)
        if not trimmed_events:
            return None

        storage_path = self._build_action_timeline_storage_path(recording_session)
        payload = json.dumps(trimmed_events, separators=(",", ":")).encode("utf-8")
        await self.storage.upload_bytes(
            "hobbes-storage",
            storage_path,
            payload,
            content_type="application/json",
        )
        return storage_path

    async def _load_persisted_action_timeline(
        self,
        session_id: str,
    ) -> list[dict]:
        persisted_events = await self.event_repository.list_for_session(session_id)
        normalized_events: list[dict] = []
        for event in persisted_events:
            normalized_events.append(
                {
                    "event_type": event.event_type,
                    "event_data": event.event_data or {},
                    "page_url": event.page_url,
                    "relative_ms": event.relative_ms,
                }
            )
        return normalized_events

    async def _import_session_as_organization_video(
        self,
        recording_session,
        *,
        video_storage_path: str,
        file_size_bytes: int,
        mime_type: str,
        source_action_timeline_path: str | None,
        keep_ranges_ms: list[dict[str, int | None]] | None = None,
    ):
        title = recording_session.title or "Demo Studio Recording"
        source_narration_offset_ms = (
            self._narration_offset_ms(recording_session)
            if recording_session.narration_start_ms is not None
            else None
        )

        # Derive trim_start_ms from the first keep range for metadata purposes
        trim_start_ms = keep_ranges_ms[0]["start_ms"] if keep_ranges_ms else 0

        effective_visible_start_ms = 0 if trim_start_ms > 0 else recording_session.visible_start_ms
        effective_narration_start_ms = 0 if trim_start_ms > 0 else recording_session.narration_start_ms
        effective_narration_offset_ms = (
            0 if trim_start_ms > 0 and recording_session.raw_audio_path else source_narration_offset_ms
        )
        video_metadata = {
            "recording_source": "demo_studio",
            "demo_recording_session_id": str(recording_session.id),
            "external_browser_session_id": recording_session.browserbase_session_id,
        }
        if source_action_timeline_path:
            video_metadata["source_action_timeline_path"] = source_action_timeline_path
        if recording_session.raw_audio_path:
            video_metadata["narration_audio_url"] = recording_session.raw_audio_path

        # Include pause interval metadata when present
        pause_intervals = self._pause_intervals_ms(recording_session)

        if recording_session.visible_start_ms is not None or recording_session.narration_start_ms is not None:
            video_metadata["recording_timing"] = {
                "visible_start_ms": effective_visible_start_ms,
                "narration_start_ms": effective_narration_start_ms,
                "narration_offset_from_visible_ms": effective_narration_offset_ms,
                "source_visible_start_ms": recording_session.visible_start_ms,
                "source_narration_start_ms": recording_session.narration_start_ms,
                "source_narration_offset_from_visible_ms": source_narration_offset_ms,
                "trim_start_ms": trim_start_ms if trim_start_ms > 0 else None,
                "trimmed_to_narration_start": trim_start_ms > 0,
                "pause_intervals_ms": pause_intervals if pause_intervals else None,
            }

        video = await self.organization_video_repository.create_video(
            organization_id=recording_session.organization_id,
            original_filename="demo-studio-recording.mp4",
            supabase_storage_path=video_storage_path,
            supabase_bucket_name="hobbes-storage",
            title=title,
            description="Recorded in Demo Studio",
            file_size_bytes=file_size_bytes,
            mime_type=mime_type,
            video_metadata=video_metadata,
        )
        # Mark as "segmenting" instead of "ready" — auto-segmentation always
        # runs after this, and the video should not appear ready in the UI
        # until segments are available.
        updated_video = await self.organization_video_repository.update_status(video.id, "segmenting")
        return updated_video or video

    @staticmethod
    async def _recover_abandoned_session_video(session_id: str) -> None:
        """Background task: fetch the Anchor video recording for an abandoned session
        and persist it in S3 / organization video library.

        This is called from the disconnect callback (which runs outside any
        request-scoped DB session), so it opens its own database session.
        A short delay is inserted to give Anchor time to finalize the recording
        file after the browser session ends.
        """
        if session_id in _recovery_in_progress:
            logger.debug("Recovery already in progress for session %s, skipping", session_id)
            return
        _recovery_in_progress.add(session_id)
        try:
            await asyncio.sleep(10)
            from db.postgres.postgres_session import get_postgres_session

            async with get_postgres_session() as db_session:
                service = DemoStudioSessionService(db_session)
                await service._recover_abandoned_session(session_id)
                await db_session.commit()
        except Exception:
            logger.exception(
                "Background video recovery failed for abandoned session %s",
                session_id,
            )
        finally:
            _recovery_in_progress.discard(session_id)

    async def _recover_abandoned_session_video_with_own_db_session(self, session_id: str) -> None:
        """Same as _recover_abandoned_session_video but used from instance methods
        that already have service-level dependencies (anchor, storage, etc.).

        Callers are expected to pre-add *session_id* to ``_recovery_in_progress``
        before scheduling this coroutine so that duplicate tasks are prevented
        even before the coroutine starts executing."""
        # Ensure we're tracked even if the caller forgot to pre-add.
        _recovery_in_progress.add(session_id)
        try:
            await asyncio.sleep(10)
            from db.postgres.postgres_session import get_postgres_session

            async with get_postgres_session() as db_session:
                service = DemoStudioSessionService(
                    db_session,
                    anchor=self.anchor,
                    capture=self.capture,
                    storage=self.storage,
                    video_fetcher=self.video_fetcher,
                    audio_fetcher=self.audio_fetcher,
                    media_muxer=self.media_muxer,
                    media_trimmer=self.media_trimmer,
                    cursor_overlay_renderer=self.cursor_overlay_renderer,
                    segmentation_runner=self.segmentation_runner,
                    background_scheduler=self.background_scheduler,
                )
                await service._recover_abandoned_session(session_id)
                await db_session.commit()
        except Exception:
            logger.exception(
                "Background video recovery failed for abandoned session %s",
                session_id,
            )
        finally:
            _recovery_in_progress.discard(session_id)

    async def _recover_abandoned_session(self, session_id: str) -> None:
        """Attempt to fetch the video recording from Anchor for an abandoned session
        and persist it as an organization video.  If audio was uploaded before the
        session was abandoned it will be muxed into the final video."""
        recording_session = await self.session_repository.get_by_id(session_id)
        if not recording_session:
            return
        if recording_session.status != "abandoned":
            return
        if recording_session.organization_video_id:
            return
        if not recording_session.browserbase_session_id:
            return

        logger.info(
            "Recovering video for abandoned demo studio session %s (anchor=%s)",
            session_id,
            recording_session.browserbase_session_id,
        )

        anchor_recording: AnchorRecording | None = None
        try:
            anchor_recording = await self._resolve_recording_artifact(
                recording_session.browserbase_session_id,
                max_attempts=30,
                interval_seconds=2.0,
            )
        except Exception:
            logger.warning(
                "Failed to resolve Anchor recording for abandoned session %s",
                session_id,
                exc_info=True,
            )

        remote_video_recording_url = (
            anchor_recording.file_link if anchor_recording else None
        )

        if not remote_video_recording_url:
            logger.warning(
                "No Anchor recording available for abandoned session %s; skipping recovery",
                session_id,
            )
            return

        try:
            recording_session = await self._wait_for_narration_audio_path(
                recording_session, max_wait_seconds=15.0
            )

            # Anchor video timeline does not start exactly at
            # ``session.created_at`` — there is a boot delay.  Compute the
            # offset (using Anchor metadata only, since abandoned sessions
            # may not have ``recording_end_ms``) and shift keep ranges onto
            # Anchor's true video timebase.  Offset of 0 (metadata missing /
            # parse failure) preserves pre-fix behaviour.
            anchor_offset_ms = self._compute_anchor_offset_ms(
                recording_session, anchor_recording,
            )
            trim_start_ms_session = self._trim_start_ms(recording_session)
            keep_ranges_session = self._keep_ranges_ms(
                recording_session, trim_start_ms=trim_start_ms_session,
            )
            keep_ranges_ms = self._shift_keep_ranges_ms(
                keep_ranges_session, anchor_offset_ms,
            )
            action_timeline_events: list[dict] = []
            try:
                action_timeline_events = await self._load_persisted_action_timeline(session_id)
            except Exception:
                logger.warning(
                    "Failed to load action timeline for abandoned session %s",
                    session_id,
                    exc_info=True,
                )
            # Events stay in their existing timebase (~Anchor-video timebase);
            # see comment in ``_finalize_stopped_session``.
            trimmed_action_timeline_events = self._trim_action_events(
                action_timeline_events, keep_ranges_ms=keep_ranges_ms,
            )

            video_storage_path, stored_video_url, file_size_bytes, mime_type = (
                await self._upload_session_recording(
                    recording_session,
                    remote_video_recording_url,
                    keep_ranges_ms=keep_ranges_ms,
                    action_events=trimmed_action_timeline_events,
                )
            )

            source_action_timeline_path = None
            try:
                source_action_timeline_path = await self._upload_action_timeline(
                    recording_session,
                    action_timeline_events,
                    keep_ranges_ms=keep_ranges_ms,
                )
            except Exception:
                logger.warning(
                    "Failed to upload action timeline for abandoned session %s",
                    session_id,
                    exc_info=True,
                )

            organization_video = await self._import_session_as_organization_video(
                recording_session,
                video_storage_path=video_storage_path,
                file_size_bytes=file_size_bytes,
                mime_type=mime_type,
                source_action_timeline_path=source_action_timeline_path,
                keep_ranges_ms=keep_ranges_ms,
            )

            await self.session_repository.update_session(
                session_id,
                raw_recording_path=stored_video_url,
                organization_video_id=organization_video.id if organization_video else None,
                error_message=None,
            )

            logger.info(
                "Successfully recovered video for abandoned session %s (video_id=%s)",
                session_id,
                organization_video.id if organization_video else None,
            )

            if organization_video:
                try:
                    await self.segmentation_runner(
                        organization_video.id,
                        organization_video.organization_id,
                    )
                except Exception:
                    logger.warning(
                        "Failed to schedule segmentation for recovered video %s",
                        organization_video.id,
                        exc_info=True,
                    )
                    await self.organization_video_repository.update_status(
                        organization_video.id, "ready",
                    )
                    await self.session.commit()
        except Exception:
            logger.exception(
                "Failed to recover video for abandoned session %s", session_id
            )

    async def _check_existing_video_in_storage(
        self,
        recording_session,
    ) -> tuple[str, str, int, str] | None:
        """Check if the processed video already exists in S3 from a previous
        (partially-successful) finalization attempt.

        Returns ``(storage_path, public_url, file_size_bytes, mime_type)`` when
        the file is found, or ``None`` otherwise.
        """
        storage_path = self._build_video_storage_path(recording_session)
        public_url = await self.storage.get_file_url("hobbes-storage", storage_path)
        logger.info(
            "[FINALIZE] Checking S3 for existing video: %s",
            storage_path,
        )
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.head(public_url, timeout=10.0, follow_redirects=True)
                logger.info(
                    "[FINALIZE] S3 HEAD response for session %s: status=%d, content-length=%s",
                    recording_session.id,
                    resp.status_code,
                    resp.headers.get("content-length", "missing"),
                )
                if resp.status_code == 200:
                    content_length = resp.headers.get("content-length")
                    content_type = resp.headers.get("content-type", "video/mp4")
                    file_size = int(content_length) if content_length else 0
                    if file_size > 0:
                        logger.info(
                            "[FINALIZE] Found existing video in S3 for session %s at %s (%d bytes)",
                            recording_session.id,
                            storage_path,
                            file_size,
                        )
                        return storage_path, public_url, file_size, content_type
        except Exception:
            logger.warning(
                "[FINALIZE] Failed to check S3 for existing video for session %s",
                recording_session.id,
                exc_info=True,
            )
        return None

    async def _finalize_stopped_session(self, session_id: str):
        recording_session = await self.session_repository.get_by_id(session_id)
        if not recording_session:
            logger.warning("[FINALIZE] Session %s not found in DB", session_id)
            return None

        logger.info(
            "[FINALIZE] Starting finalization for session %s (status=%s, org_video=%s, bb_session=%s)",
            session_id,
            recording_session.status,
            recording_session.organization_video_id,
            recording_session.browserbase_session_id,
        )

        try:
            recording_session = await self._wait_for_narration_audio_path(recording_session)

            # Log a warning when visible_start_ms is missing — this is the
            # primary indicator that audio/video sync may be unreliable.
            if (
                recording_session.narration_start_ms is not None
                and recording_session.visible_start_ms is None
            ):
                logger.warning(
                    "[FINALIZE] visible_start_ms is NULL for session %s "
                    "(narration_start_ms=%s, raw_audio_path=%s); "
                    "audio/video sync offset will use capped fallback",
                    session_id,
                    recording_session.narration_start_ms,
                    bool(recording_session.raw_audio_path),
                )

            # ── 1. Check S3 first — if the video was already uploaded by a
            #       previous (partially-successful) finalization, skip Anchor
            #       entirely and use it directly.
            existing_video = await self._check_existing_video_in_storage(recording_session)

            stored_video_url: str | None = None
            organization_video = None

            # ── 2. Resolve Anchor recording metadata BEFORE computing trim /
            #       keep ranges so we can correct for the Anchor browser boot
            #       delay (its video timeline does not start exactly at
            #       ``session.created_at``).  When an existing S3 artifact
            #       exists we skip the Anchor call entirely and fall back to
            #       a zero offset (pre-fix behaviour for that path).
            anchor_recording: AnchorRecording | None = None
            if not existing_video and recording_session.browserbase_session_id:
                try:
                    anchor_recording = await self._resolve_recording_artifact(
                        recording_session.browserbase_session_id
                    )
                except Exception:
                    logger.warning(
                        "Failed to resolve Anchor Browser recording artifacts for %s",
                        recording_session.browserbase_session_id,
                        exc_info=True,
                    )

            anchor_offset_ms = self._compute_anchor_offset_ms(
                recording_session, anchor_recording,
            )

            # Build keep ranges in session timebase (existing logic), then
            # shift onto Anchor's true video timebase.  When anchor_offset_ms
            # is 0 (metadata unavailable, parse failure, or existing-video
            # path), the shifted ranges equal the session-timebase ranges —
            # preserving pre-fix behaviour exactly.  The metadata
            # ``trim_start_ms`` stored on the organization video is derived
            # from ``keep_ranges_ms[0]["start_ms"]`` inside
            # ``_import_session_as_organization_video``, so the shift flows
            # through to persisted metadata automatically.
            trim_start_ms_session = self._trim_start_ms(recording_session)
            keep_ranges_session = self._keep_ranges_ms(
                recording_session, trim_start_ms=trim_start_ms_session,
            )
            keep_ranges_ms = self._shift_keep_ranges_ms(
                keep_ranges_session, anchor_offset_ms,
            )

            action_timeline_events: list[dict] = []
            try:
                action_timeline_events = await self._load_persisted_action_timeline(session_id)
            except Exception:
                logger.warning(
                    "Failed to load action timeline for demo studio session %s",
                    session_id,
                    exc_info=True,
                )
                action_timeline_events = []
            # Action events are recorded in capture-start timebase (which is
            # already ~Anchor-video timebase, since capture only begins after
            # CDP handshake + page attach — both requiring Anchor to be up).
            # They are therefore trimmed against ``keep_ranges_ms`` (now in
            # Anchor timebase) without any additional shift.
            trimmed_action_timeline_events = self._trim_action_events(
                action_timeline_events,
                keep_ranges_ms=keep_ranges_ms,
            )

            if existing_video:
                # Video already in S3 — use it directly, no Anchor needed.
                video_storage_path, stored_video_url, file_size_bytes, mime_type = existing_video
                logger.info(
                    "[FINALIZE] Using existing S3 video for session %s (%d bytes)",
                    session_id,
                    file_size_bytes,
                )
            else:
                # ── 3. No video in S3 yet — use the Anchor recording we
                #       resolved above.
                logger.info(
                    "[FINALIZE] No existing S3 video, trying Anchor for session %s",
                    session_id,
                )
                remote_video_recording_url = (
                    anchor_recording.file_link if anchor_recording else None
                )

                if not remote_video_recording_url:
                    raise RuntimeError(
                        f"No video available for session {session_id}: "
                        f"no previously uploaded video in S3 and Anchor "
                        f"recording is unavailable."
                    )

                logger.info(
                    "[FINALIZE] Downloading video from Anchor for session %s",
                    session_id,
                )
                video_storage_path, stored_video_url, file_size_bytes, mime_type = await self._upload_session_recording(
                    recording_session,
                    remote_video_recording_url,
                    keep_ranges_ms=keep_ranges_ms,
                    action_events=trimmed_action_timeline_events,
                )

            # ── 3. Create the organization video record.
            source_action_timeline_path = None
            try:
                source_action_timeline_path = await self._upload_action_timeline(
                    recording_session,
                    action_timeline_events,
                    keep_ranges_ms=keep_ranges_ms,
                )
            except Exception:
                logger.warning(
                    "Failed to upload action timeline for demo studio session %s",
                    session_id,
                    exc_info=True,
                )

            logger.info(
                "[FINALIZE] Creating organization video for session %s (path=%s, size=%d)",
                session_id,
                video_storage_path,
                file_size_bytes,
            )
            organization_video = await self._import_session_as_organization_video(
                recording_session,
                video_storage_path=video_storage_path,
                file_size_bytes=file_size_bytes,
                mime_type=mime_type,
                source_action_timeline_path=source_action_timeline_path,
                keep_ranges_ms=keep_ranges_ms,
            )

            updated_session = await self.session_repository.update_session(
                session_id,
                status="complete",
                completed_at=datetime.now(timezone.utc),
                raw_recording_path=stored_video_url,
                organization_video_id=organization_video.id if organization_video else None,
                error_message=None,
            )
            logger.info(
                "[FINALIZE] Session %s finalized successfully (org_video_id=%s)",
                session_id,
                organization_video.id if organization_video else None,
            )
            if organization_video:
                try:
                    await self.segmentation_runner(
                        organization_video.id,
                        organization_video.organization_id,
                    )
                except Exception:
                    logger.warning(
                        "Failed to schedule segmentation for organization video %s",
                        organization_video.id,
                        exc_info=True,
                    )
                    await self.organization_video_repository.update_status(
                        organization_video.id, "ready",
                    )
                    await self.session.commit()
            return updated_session or recording_session
        except Exception as exc:
            logger.exception("[FINALIZE] Failed to finalize demo studio session %s", session_id)
            updated_session = await self.session_repository.update_session(
                session_id,
                status="failed",
                error_message=str(exc),
            )
            return updated_session or recording_session

    async def _finalize_stopped_session_in_background(
        self,
        session_id: str,
        *,
        max_retries: int = 2,
    ) -> None:
        from db.postgres.postgres_session import get_postgres_session

        logger.info("[FINALIZE] Background finalization task started for session %s", session_id)
        _finalization_in_progress.add(session_id)
        last_exc: Exception | None = None
        try:
            for attempt in range(1 + max_retries):
                try:
                    async with get_postgres_session() as background_session:
                        service = DemoStudioSessionService(
                            background_session,
                            anchor=self.anchor,
                            capture=self.capture,
                            storage=self.storage,
                            video_fetcher=self.video_fetcher,
                            audio_fetcher=self.audio_fetcher,
                            media_muxer=self.media_muxer,
                            media_trimmer=self.media_trimmer,
                            cursor_overlay_renderer=self.cursor_overlay_renderer,
                            segmentation_runner=self.segmentation_runner,
                            background_scheduler=self.background_scheduler,
                        )
                        await service._finalize_stopped_session(session_id)
                        await background_session.commit()
                    return  # success
                except Exception as exc:
                    last_exc = exc
                    if attempt < max_retries:
                        wait_seconds = 2 ** attempt  # 1s, 2s
                        logger.warning(
                            "Finalization attempt %d/%d failed for session %s, "
                            "retrying in %ds: %s",
                            attempt + 1,
                            1 + max_retries,
                            session_id,
                            wait_seconds,
                            exc,
                        )
                        await asyncio.sleep(wait_seconds)
            # All retries exhausted — log and let the session stay in its
            # current state (``_finalize_stopped_session`` already tries to
            # mark it "failed" internally, but that may also fail if the DB
            # connection is broken).
            logger.exception(
                "All %d finalization attempts failed for session %s",
                1 + max_retries,
                session_id,
                exc_info=last_exc,
            )
        finally:
            _finalization_in_progress.discard(session_id)

    async def retry_finalization(self, session_id: str):
        """Re-run finalization for a session that genuinely failed.

        Allowed when the session is in 'failed' status, or when it is
        'complete' but missing an ``organization_video_id`` (which indicates
        a previous finalization silently finished without creating the org
        video — e.g. because the Anchor recording had expired).

        Sessions in 'processing' status are *not* retryable — finalization is
        still running with its own internal retries.  If the background task
        crashes without transitioning the status, the stale-processing sweeper
        will move it to 'failed' so it becomes retryable."""
        recording_session = await self.session_repository.get_by_id(session_id)
        if not recording_session:
            return None

        complete_without_video = (
            recording_session.status == "complete"
            and not recording_session.organization_video_id
        )
        if recording_session.status != "failed" and not complete_without_video:
            raise ValueError(
                f"Session {session_id} is in '{recording_session.status}' status; "
                f"retry is only allowed for 'failed' sessions or "
                f"'complete' sessions missing an organization video."
            )

        # Reset to processing so _finalize_stopped_session can run cleanly
        await self.session_repository.update_session(
            session_id,
            status="processing",
            error_message=None,
        )

        self.background_scheduler(
            self._finalize_stopped_session_in_background(session_id)
        )

        return await self.session_repository.get_by_id(session_id)

    async def stop_session(
        self, session_id: str, *, client_elapsed_ms: int | None = None,
    ):
        recording_session = await self.session_repository.get_by_id_for_update(session_id)
        if not recording_session:
            return None

        if recording_session.status in {"complete", "failed"}:
            return recording_session

        try:
            # Single authoritative stop timestamp — used for both closing an
            # active pause *and* recording_end_ms so there is no skew.
            elapsed_ms = self._resolve_elapsed_ms(
                recording_session, client_elapsed_ms,
            )

            # Close any active pause before transitioning to processing so
            # that _finalize_stopped_session sees a clean set of completed
            # pause intervals.
            controls = self._recording_controls(recording_session)
            if controls.get("active_pause_start_ms") is not None:
                pause_interval = {
                    "start_ms": int(controls["active_pause_start_ms"]),
                    "end_ms": elapsed_ms,
                }
                updated_json = self._updated_recording_controls_payload(
                    recording_session,
                    active_pause_start_ms=None,
                    new_pause_interval=pause_interval,
                )
                updated_json["recording_controls"]["recording_end_ms"] = elapsed_ms
                recording_session = await self.session_repository.update_session(
                    session_id, planned_walkthrough_json=updated_json,
                ) or recording_session
            else:
                # Not paused — just store recording_end_ms
                existing_pwj = getattr(
                    recording_session, "planned_walkthrough_json", None,
                ) or {}
                controls_dict = dict(existing_pwj.get("recording_controls", {}))
                controls_dict["recording_end_ms"] = elapsed_ms
                updated_pwj = dict(existing_pwj)
                updated_pwj["recording_controls"] = controls_dict
                recording_session = await self.session_repository.update_session(
                    session_id, planned_walkthrough_json=updated_pwj,
                ) or recording_session

            # Mark the session as "processing" BEFORE draining the capture so
            # that if the CDP websocket close fires the on_disconnect callback,
            # the status check there (``not in ("active", "launching")``) will
            # prevent it from marking this session as "abandoned" and spawning
            # a competing recovery task.
            updated_session = await self.session_repository.update_session(
                session_id,
                status="processing",
                error_message=None,
            )

            raw_events = await self.capture.drain_and_stop(session_id)
            if raw_events:
                await self.event_repository.create_events_bulk(session_id, raw_events)

            if recording_session.browserbase_session_id:
                await self.anchor.close_session(recording_session.browserbase_session_id)

            self.background_scheduler(
                self._finalize_stopped_session_in_background(session_id)
            )

            return updated_session or recording_session
        except Exception as exc:
            logger.exception("Failed to stop demo studio session %s", session_id)
            updated_session = await self.session_repository.update_session(
                session_id,
                status="failed",
                error_message=str(exc),
            )
            return updated_session or recording_session

    async def upload_audio(
        self,
        session_id: str,
        *,
        file_bytes: bytes,
        content_type: str,
        segment_index: int = 0,
    ):
        recording_session = await self.session_repository.get_by_id(session_id)
        if not recording_session:
            return None, None

        # Use segment-indexed filename so multiple segments don't overwrite
        filename = f"narration_{segment_index}.webm"
        storage_path = (
            "anchor_audio_recordings/"
            f"{recording_session.organization_id}/{recording_session.id}/{filename}"
        )
        audio_url = await self.storage.upload_bytes(
            "hobbes-storage",
            storage_path,
            file_bytes,
            content_type=content_type,
        )

        # Re-read under row lock so the JSON read-modify-write is
        # serialized against concurrent pause/resume/stop writers.
        locked_session = await self.session_repository.get_by_id_for_update(
            recording_session.id,
        )
        if not locked_session:
            return audio_url, None

        # Track segment in planned_walkthrough_json.recording_controls.audio_segments
        existing_pwj = getattr(locked_session, "planned_walkthrough_json", None) or {}
        controls = dict(existing_pwj.get("recording_controls", {}))
        segments = list(controls.get("audio_segments", []))
        # Replace existing entry for this index, or append
        segments = [s for s in segments if s.get("segment_index") != segment_index]
        segments.append({"url": audio_url, "segment_index": segment_index})
        segments.sort(key=lambda s: s.get("segment_index", 0))
        controls["audio_segments"] = segments
        updated_pwj = dict(existing_pwj)
        updated_pwj["recording_controls"] = controls

        updated_session = await self.session_repository.update_session(
            locked_session.id,
            raw_audio_path=audio_url,
            planned_walkthrough_json=updated_pwj,
        )
        return audio_url, updated_session or locked_session
