"""
Authenticated API routes for managed demo studio recording sessions.
"""

import asyncio
import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import ensure_user_org_access, get_current_user
from auth.schemas import UserResponse
from auth.session_dependency import get_session
from .schemas import (
    DemoRecordingAudioUploadResponse,
    DemoRecordingEventListResponse,
    DemoRecordingFileUploadResponse,
    DemoRecordingNavigationResponse,
    DemoRecordingSessionCreateRequest,
    DemoRecordingSessionListResponse,
    DemoRecordingSessionNavigateRequest,
    DemoRecordingSessionResponse,
    DemoRecordingSessionTimingRequest,
    DemoRecordingUploadedFilesResponse,
    FileChooserStatusResponse,
    ResolveFileChooserRequest,
    ResolveFileChooserResponse,
    TimedActionRequest,
)
from .services.anchor_service import anchor_service
from .services.capture_service import capture_service
from .services.session_service import DemoStudioSessionService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/demo-studio/sessions", tags=["Demo Studio"])


LOGIN_DETECTION_JS = """
(function() {
    try {
        var url = window.location.href.toLowerCase();
        var authPaths = ['/login', '/signin', '/sign-in', '/auth', '/sso'];
        for (var i = 0; i < authPaths.length; i++) {
            if (url.indexOf(authPaths[i]) !== -1) return true;
        }

        if (document.querySelector('input[type="password"]')) return true;

        var emailOrUser = document.querySelectorAll('input[type="email"], input[name*="user"], input[name*="email"]');
        if (emailOrUser.length > 0) {
            var visibleInputs = document.querySelectorAll('input:not([type="hidden"])');
            if (visibleInputs.length <= 4) return true;
        }

        var buttons = document.querySelectorAll('button, a, input[type="submit"]');
        var authTexts = ['sign in', 'log in', 'login', 'signin'];
        for (var j = 0; j < buttons.length; j++) {
            var text = (buttons[j].textContent || buttons[j].value || '').toLowerCase().trim();
            for (var k = 0; k < authTexts.length; k++) {
                if (text === authTexts[k]) return true;
            }
        }

        var forms = document.querySelectorAll('form');
        for (var f = 0; f < forms.length; f++) {
            var action = (forms[f].action || '').toLowerCase();
            for (var p = 0; p < authPaths.length; p++) {
                if (action.indexOf(authPaths[p]) !== -1) return true;
            }
        }

        return false;
    } catch (e) {
        return false;
    }
})()
"""


async def _detect_login_form(session_id: str) -> bool:
    """Best-effort login screen detection on the active managed browser page."""
    try:
        await asyncio.sleep(2)
        result = await capture_service.send_command(
            session_id,
            "Runtime.evaluate",
            {"expression": LOGIN_DETECTION_JS, "returnByValue": True},
        )
        return bool(result.get("result", {}).get("result", {}).get("value", False))
    except Exception:
        return False


@router.get("/", response_model=DemoRecordingSessionListResponse)
async def list_demo_recording_sessions(
    organization_id: str = Query(...),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    ensure_user_org_access(current_user, organization_id)

    try:
        organization_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid organization ID format",
        )

    service = DemoStudioSessionService(session)
    sessions, total = await service.list_sessions(
        organization_uuid,
        limit=limit,
        offset=offset,
    )
    return DemoRecordingSessionListResponse(
        sessions=sessions,
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/",
    response_model=DemoRecordingSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_demo_recording_session(
    request: DemoRecordingSessionCreateRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    ensure_user_org_access(current_user, request.organization_id)

    try:
        organization_uuid = UUID(request.organization_id)
        user_uuid = UUID(str(current_user.id))
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid UUID in request",
        )

    service = DemoStudioSessionService(session)
    try:
        created = await service.create_session(
            organization_id=organization_uuid,
            created_by_user_id=user_uuid,
            title=request.title,
            timezone_name=request.timezone,
            initial_url=request.initial_url,
        )
        return created
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        )


@router.get("/{session_id}", response_model=DemoRecordingSessionResponse)
async def get_demo_recording_session(
    session_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))
    return recording_session


@router.post("/{session_id}/reconnect", response_model=DemoRecordingSessionResponse)
async def reconnect_demo_recording_session(
    session_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    try:
        reconnected = await service.reconnect_session(session_id)
        return reconnected
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


@router.post("/{session_id}/stop", response_model=DemoRecordingSessionResponse)
async def stop_demo_recording_session(
    session_id: str,
    body: Optional[TimedActionRequest] = None,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))
    client_elapsed_ms = body.client_elapsed_ms if body else None
    stopped = await service.stop_session(session_id, client_elapsed_ms=client_elapsed_ms)
    if not stopped:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    return stopped


@router.post("/{session_id}/pause", response_model=DemoRecordingSessionResponse)
async def pause_demo_recording_session(
    session_id: str,
    body: Optional[TimedActionRequest] = None,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    try:
        client_elapsed_ms = body.client_elapsed_ms if body else None
        paused = await service.pause_session(session_id, client_elapsed_ms=client_elapsed_ms)
        if not paused:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
        return paused
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post("/{session_id}/resume", response_model=DemoRecordingSessionResponse)
async def resume_demo_recording_session(
    session_id: str,
    body: Optional[TimedActionRequest] = None,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    try:
        client_elapsed_ms = body.client_elapsed_ms if body else None
        resumed = await service.resume_session(session_id, client_elapsed_ms=client_elapsed_ms)
        if not resumed:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
        return resumed
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post("/{session_id}/retry-finalization", response_model=DemoRecordingSessionResponse)
async def retry_demo_recording_finalization(
    session_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    try:
        retried = await service.retry_finalization(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if not retried:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    return retried


@router.post("/{session_id}/audio", response_model=DemoRecordingAudioUploadResponse)
async def upload_demo_recording_audio(
    session_id: str,
    file: UploadFile = File(...),
    segment_index: int = Query(0, ge=0),
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    content_type = file.content_type or "audio/webm"
    if not content_type.startswith("audio/"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file must be an audio asset.",
        )

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded audio file is empty.",
        )

    try:
        audio_url, updated_session = await service.upload_audio(
            session_id,
            file_bytes=file_bytes,
            content_type=content_type,
            segment_index=segment_index,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    if not audio_url or not updated_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    return DemoRecordingAudioUploadResponse(
        audio_url=audio_url,
        session=updated_session,
    )


@router.post("/{session_id}/keepalive", response_model=DemoRecordingSessionResponse)
async def keepalive_demo_recording_session(
    session_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    result = await service.keepalive_session(session_id)
    if not result:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    return result


@router.post("/{session_id}/timing", response_model=DemoRecordingSessionResponse)
async def mark_demo_recording_timing(
    session_id: str,
    request: DemoRecordingSessionTimingRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    try:
        updated_session = await service.mark_timing_event(
            session_id,
            event_type=request.event_type,
            client_elapsed_ms=request.client_elapsed_ms,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if not updated_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    return updated_session


@router.post("/{session_id}/navigate", response_model=DemoRecordingNavigationResponse)
async def navigate_demo_recording_session(
    session_id: str,
    request: DemoRecordingSessionNavigateRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    try:
        url = await capture_service.navigate_to(session_id, request.url)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))

    login_detected = await _detect_login_form(session_id)
    return DemoRecordingNavigationResponse(
        status="ok",
        url=url,
        login_detected=login_detected,
    )


@router.get("/{session_id}/events", response_model=DemoRecordingEventListResponse)
async def list_demo_recording_events(
    session_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))
    events = await service.get_events(session_id)
    return DemoRecordingEventListResponse(events=events)


# ------------------------------------------------------------------
# Browser file upload endpoints
# ------------------------------------------------------------------


@router.post("/{session_id}/upload-file", response_model=DemoRecordingFileUploadResponse)
async def upload_file_to_browser(
    session_id: str,
    file: UploadFile = File(...),
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Upload a file to the Anchor Browser session so it can be used with file inputs."""
    logger.info(
        "upload-file request received for session %s (filename=%s, size=%s, content_type=%s)",
        session_id,
        file.filename,
        file.size,
        file.content_type,
    )
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    anchor_session_id = recording_session.browserbase_session_id
    if not anchor_session_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Session has no active browser.",
        )

    # Cap uploads at 25MB to avoid loading very large payloads into memory and
    # to give users a clear error rather than a vague Anchor 400. Anchor's own
    # file-size limit isn't documented; 25MB covers typical PDFs/images used in
    # product demos.
    max_upload_bytes = 25 * 1024 * 1024
    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )
    if len(file_bytes) > max_upload_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File is too large. The maximum size is 25MB.",
        )

    raw_filename = file.filename or "upload"
    try:
        filename = capture_service.sanitize_filename(raw_filename)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    content_type = file.content_type or "application/octet-stream"

    try:
        await anchor_service.upload_file(
            anchor_session_id,
            filename=filename,
            file_bytes=file_bytes,
            content_type=content_type,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    await capture_service.register_uploaded_file(session_id, filename, file_bytes, content_type)
    return DemoRecordingFileUploadResponse(status="ok", filename=filename)


@router.get("/{session_id}/uploaded-files", response_model=DemoRecordingUploadedFilesResponse)
async def list_uploaded_files(
    session_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """List files that have been uploaded to the browser session."""
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))
    files = await capture_service.get_uploaded_files(session_id)
    return DemoRecordingUploadedFilesResponse(files=files)


@router.get("/{session_id}/file-chooser-status", response_model=FileChooserStatusResponse)
async def get_file_chooser_status(
    session_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Poll whether the browser has an open file chooser dialog."""
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    pending = capture_service.get_pending_file_chooser(session_id)
    if pending:
        return FileChooserStatusResponse(pending=True, mode=pending.get("mode"))
    return FileChooserStatusResponse(pending=False)


@router.post("/{session_id}/resolve-file-chooser", response_model=ResolveFileChooserResponse)
async def resolve_file_chooser(
    session_id: str,
    request: ResolveFileChooserRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Set files on the pending file chooser dialog in the browser."""
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    try:
        await capture_service.resolve_file_chooser(session_id, request.filenames)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return ResolveFileChooserResponse(status="ok")


@router.post("/{session_id}/cancel-file-chooser", response_model=ResolveFileChooserResponse)
async def cancel_file_chooser(
    session_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Dismiss the pending file chooser dialog without selecting files."""
    service = DemoStudioSessionService(session)
    recording_session = await service.get_session(session_id)
    if not recording_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    ensure_user_org_access(current_user, str(recording_session.organization_id))

    try:
        await capture_service.cancel_file_chooser(session_id)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return ResolveFileChooserResponse(status="ok")
