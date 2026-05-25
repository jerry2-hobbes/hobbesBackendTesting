"""Remote browser routes for Daytona demo sandboxes."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, status
from fastapi.responses import StreamingResponse

from auth.schemas import UserResponse
from widget.daytona_launch import verify_widget_daytona_sandbox_access_token

from .browser_observation import (
    compact_remote_browser_interactive_elements,
    hobbes_demo_page_context,
)
from .gemini_live_route import connect_daytona_remote_browser_gemini_live_session
from .remote_browser import RemoteBrowserError, RemoteBrowserVideoTrack, remote_browser_store
from .remote_browser_agent import (
    _execute_remote_browser_agent_run,
    _remote_agent_sse,
)
from .remote_browser_controller import (
    remote_browser_cdp_port,
    remote_browser_runtime,
    sandbox_input_controller_enabled,
    sandbox_input_controller_port,
    send_sandbox_input_controller,
    start_daytona_remote_browser_controller,
    start_sandbox_input_controller,
    stop_daytona_remote_browser_controller,
)
from .remote_browser_realtime import (
    REALTIME_WEBRTC_URL,
    build_remote_browser_realtime_session_config,
    configure_aiortc_video_bitrate,
    create_openai_realtime_client_secret,
    daytona_webrtc_ice_servers,
    daytona_webrtc_rtc_configuration,
    preferred_video_codecs,
    remote_browser_voice_tool_definitions,
)
from .route_auth import (
    auth_bypass_enabled,
    ensure_org_access,
    ensure_sandbox_org_access,
    get_daytona_demo_user,
)
from .schemas import (
    DaytonaRemoteBrowserAgentRunRequest,
    DaytonaRemoteBrowserAgentRunResponse,
    DaytonaRemoteBrowserInputRequest,
    DaytonaRemoteBrowserInputResponse,
    DaytonaRemoteBrowserObservationResponse,
    DaytonaRemoteBrowserScreenshotResponse,
    DaytonaRemoteBrowserSessionRequest,
    DaytonaRemoteBrowserSessionResponse,
    DaytonaRemoteBrowserVoiceSessionRequest,
    DaytonaRemoteBrowserVoiceSessionResponse,
    DaytonaRemoteBrowserWebRTCAnswerResponse,
    DaytonaRemoteBrowserWebRTCIceServersResponse,
    DaytonaRemoteBrowserWebRTCOfferRequest,
)
from .service import (
    LABEL_PORT,
    DaytonaSandboxError,
    DaytonaSandboxSummary,
    daytona_demo_service,
)

router = APIRouter()
logger = logging.getLogger(__name__)


async def _describe_sandbox_or_502(sandbox_id: str) -> DaytonaSandboxSummary:
    try:
        return await daytona_demo_service.describe_sandbox(sandbox_id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


@router.post(
    "/{sandbox_id}/remote-browser/session",
    response_model=DaytonaRemoteBrowserSessionResponse,
)
async def start_daytona_remote_browser_session(
    sandbox_id: str,
    request: DaytonaRemoteBrowserSessionRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=request.organization_id,
        current_user=current_user,
    )
    try:
        if remote_browser_runtime() == "daytona":
            session_id = remote_browser_store.new_session_id()
            cdp_port = remote_browser_cdp_port()
            input_controller_port = sandbox_input_controller_port()
            browser_url = f"http://127.0.0.1:{sandbox.labels.get(LABEL_PORT) or 5173}"
            await start_daytona_remote_browser_controller(
                daytona_demo_service,
                sandbox_id=sandbox_id,
                session_id=session_id,
                width=request.width,
                height=request.height,
                device_scale_factor=request.device_scale_factor,
                port=cdp_port,
            )
            try:
                cdp_preview = await daytona_demo_service.create_preview(
                    sandbox_id,
                    port=cdp_port,
                    expires_in_seconds=24 * 60 * 60,
                )
                session = await remote_browser_store.start_remote_cdp(
                    session_id=session_id,
                    sandbox_id=sandbox_id,
                    organization_id=request.organization_id,
                    url=browser_url,
                    cdp_http_url=cdp_preview.url,
                    width=request.width,
                    height=request.height,
                    device_scale_factor=request.device_scale_factor,
                    port=cdp_port,
                )
                if sandbox_input_controller_enabled():
                    candidate_token = secrets.token_urlsafe(32)
                    try:
                        await start_sandbox_input_controller(
                            daytona_demo_service,
                            sandbox_id=sandbox_id,
                            session_id=session_id,
                            cdp_port=cdp_port,
                            input_controller_port=input_controller_port,
                            token=candidate_token,
                        )
                        input_controller_preview = await daytona_demo_service.create_preview(
                            sandbox_id,
                            port=input_controller_port,
                            expires_in_seconds=24 * 60 * 60,
                        )
                        await remote_browser_store.set_input_controller(
                            session_id=session_id,
                            sandbox_id=sandbox_id,
                            organization_id=request.organization_id,
                            input_controller_url=input_controller_preview.url.rstrip("/"),
                            input_controller_token=candidate_token,
                        )
                        logger.info(
                            "Started Daytona sandbox input controller",
                            extra={
                                "sandbox_id": sandbox_id,
                                "session_id": session_id,
                                "port": input_controller_port,
                            },
                        )
                    except Exception:
                        logger.exception(
                            "Failed to start Daytona sandbox input controller; falling back to backend input path",
                            extra={"sandbox_id": sandbox_id, "session_id": session_id},
                        )
            except Exception:
                await stop_daytona_remote_browser_controller(
                    daytona_demo_service,
                    sandbox_id=sandbox_id,
                    session_id=session_id,
                    port=cdp_port,
                    input_controller_port=input_controller_port,
                )
                raise
        else:
            session = await remote_browser_store.start(
                sandbox_id=sandbox_id,
                organization_id=request.organization_id,
                url=request.url,
                width=request.width,
                height=request.height,
                device_scale_factor=request.device_scale_factor,
            )
    except RemoteBrowserError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except DaytonaSandboxError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    return DaytonaRemoteBrowserSessionResponse(
        sandbox_id=sandbox_id,
        organization_id=request.organization_id,
        session_id=session.session_id,
        url=session.url,
        width=session.width,
        height=session.height,
        device_scale_factor=session.device_scale_factor,
    )


@router.get(
    "/{sandbox_id}/remote-browser/{session_id}/screenshot",
    response_model=DaytonaRemoteBrowserScreenshotResponse,
)
async def get_daytona_remote_browser_screenshot(
    sandbox_id: str,
    session_id: str,
    organization_id: str = Query(..., min_length=1),
    quality: int = Query(82, ge=1, le=100),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=organization_id,
        current_user=current_user,
    )
    try:
        session = await remote_browser_store.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
        screenshot = await session.screenshot(quality=quality)
    except RemoteBrowserError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return DaytonaRemoteBrowserScreenshotResponse(**screenshot)


@router.get(
    "/{sandbox_id}/remote-browser/{session_id}/observe",
    response_model=DaytonaRemoteBrowserObservationResponse,
)
async def observe_daytona_remote_browser(
    sandbox_id: str,
    session_id: str,
    organization_id: str = Query(..., min_length=1),
    quality: int = Query(68, ge=1, le=100),
    max_candidates: int = Query(40, ge=1, le=80),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=organization_id,
        current_user=current_user,
    )
    try:
        session = await remote_browser_store.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
        event = await session.observe(quality=quality)
        candidates = compact_remote_browser_interactive_elements(
            event.get("interactive_elements") or [],
            max_candidates=max_candidates,
        )
    except RemoteBrowserError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return DaytonaRemoteBrowserObservationResponse(
        sandbox_id=sandbox_id,
        organization_id=organization_id,
        session_id=session_id,
        url=str(event.get("url") or ""),
        path=str(event.get("path") or ""),
        title=str(event.get("title") or ""),
        visible_text=str(event.get("visible_text") or "")[:1800],
        ready_state=str(event.get("ready_state") or ""),
        viewport=event.get("viewport") if isinstance(event.get("viewport"), dict) else {},
        interactive_elements=candidates,
        page_context=hobbes_demo_page_context(event, candidates),
        screenshot=event.get("screenshot") if isinstance(event.get("screenshot"), dict) else {},
    )


@router.get(
    "/{sandbox_id}/remote-browser/{session_id}/webrtc/ice-servers",
    response_model=DaytonaRemoteBrowserWebRTCIceServersResponse,
)
async def get_daytona_remote_browser_webrtc_ice_servers(
    sandbox_id: str,
    session_id: str,
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=organization_id,
        current_user=current_user,
    )
    try:
        await remote_browser_store.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
    except RemoteBrowserError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    ice_servers, source, ttl = await daytona_webrtc_ice_servers()
    return DaytonaRemoteBrowserWebRTCIceServersResponse(
        sandbox_id=sandbox_id,
        organization_id=organization_id,
        session_id=session_id,
        ice_servers=ice_servers,
        source=source,
        ttl=ttl,
    )


@router.post(
    "/{sandbox_id}/remote-browser/{session_id}/webrtc/offer",
    response_model=DaytonaRemoteBrowserWebRTCAnswerResponse,
)
async def create_daytona_remote_browser_webrtc_answer(
    sandbox_id: str,
    session_id: str,
    request: DaytonaRemoteBrowserWebRTCOfferRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=request.organization_id,
        current_user=current_user,
    )
    try:
        from aiortc import RTCPeerConnection, RTCSessionDescription
    except ImportError as exc:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="WebRTC streaming requires the aiortc package in the backend image.",
        ) from exc

    try:
        session = await remote_browser_store.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=request.organization_id,
        )
        peer_connection = RTCPeerConnection(configuration=await daytona_webrtc_rtc_configuration())
        session.register_peer_connection(peer_connection)

        @peer_connection.on("connectionstatechange")
        async def on_connectionstatechange() -> None:
            if peer_connection.connectionState in {"failed", "closed", "disconnected"}:
                session.unregister_peer_connection(peer_connection)
                await peer_connection.close()

        configure_aiortc_video_bitrate(request.max_bitrate_bps)
        video_track = RemoteBrowserVideoTrack.create(
            session,
            fps=request.fps,
            quality=request.quality,
            source=request.source,
        )
        transceiver = peer_connection.addTransceiver(video_track, direction="sendonly")
        preferred_codecs = preferred_video_codecs(request.codec)
        if preferred_codecs:
            transceiver.setCodecPreferences(preferred_codecs)
        await peer_connection.setRemoteDescription(
            RTCSessionDescription(sdp=request.sdp, type=request.type)
        )
        answer = await peer_connection.createAnswer()
        await peer_connection.setLocalDescription(answer)
    except RemoteBrowserError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception("Failed to create Daytona remote browser WebRTC answer")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to create remote browser WebRTC answer.",
        ) from exc

    return DaytonaRemoteBrowserWebRTCAnswerResponse(
        sandbox_id=sandbox_id,
        organization_id=request.organization_id,
        session_id=session_id,
        sdp=peer_connection.localDescription.sdp,
        type="answer",
    )


@router.post(
    "/{sandbox_id}/remote-browser/{session_id}/voice/session",
    response_model=DaytonaRemoteBrowserVoiceSessionResponse,
)
async def create_daytona_remote_browser_voice_session(
    sandbox_id: str,
    session_id: str,
    request: DaytonaRemoteBrowserVoiceSessionRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=request.organization_id,
        current_user=current_user,
    )
    try:
        await remote_browser_store.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=request.organization_id,
        )
    except RemoteBrowserError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    session_config = build_remote_browser_realtime_session_config(
        sandbox_id=sandbox_id,
        session_id=session_id,
        request=request,
    )
    client_secret = await create_openai_realtime_client_secret(session_config)

    return DaytonaRemoteBrowserVoiceSessionResponse(
        sandbox_id=sandbox_id,
        organization_id=request.organization_id,
        session_id=session_id,
        realtime_url=REALTIME_WEBRTC_URL,
        session=session_config,
        tools=remote_browser_voice_tool_definitions(),
        client_secret=client_secret,
    )


@router.websocket("/{sandbox_id}/remote-browser/{session_id}/gemini/live")
async def connect_daytona_remote_browser_gemini_live(
    websocket: WebSocket,
    sandbox_id: str,
    session_id: str,
    organization_id: str = Query(..., min_length=1),
    model: str = Query("", min_length=0),
    sandbox_access_token: str = Query("", min_length=0),
):
    def _websocket_access_enabled() -> bool:
        if auth_bypass_enabled():
            return True
        return (
            verify_widget_daytona_sandbox_access_token(
                sandbox_access_token,
                organization_id=organization_id,
                sandbox_id=sandbox_id,
            )
            is not None
        )

    await connect_daytona_remote_browser_gemini_live_session(
        websocket=websocket,
        sandbox_id=sandbox_id,
        session_id=session_id,
        organization_id=organization_id,
        model=model,
        auth_bypass_enabled=_websocket_access_enabled,
        execute_remote_browser_agent_run=_execute_remote_browser_agent_run,
    )


@router.get("/{sandbox_id}/remote-browser/{session_id}/stream")
async def stream_daytona_remote_browser(
    sandbox_id: str,
    session_id: str,
    request: Request,
    organization_id: str = Query(..., min_length=1),
    fps: int = Query(12, ge=1, le=30),
    quality: int = Query(82, ge=1, le=100),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=organization_id,
        current_user=current_user,
    )
    try:
        session = await remote_browser_store.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
    except RemoteBrowserError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    boundary = "hobbes-remote-browser-frame"
    frame_delay = 1 / fps

    async def frame_generator():
        while not await request.is_disconnected():
            try:
                frame = await session.screenshot_jpeg_bytes(quality=quality)
            except Exception:
                logger.exception("Failed to capture remote browser stream frame")
                break
            if frame:
                yield (
                    f"--{boundary}\r\n"
                    "Content-Type: image/jpeg\r\n"
                    f"Content-Length: {len(frame)}\r\n"
                    "Cache-Control: no-store\r\n"
                    "\r\n"
                ).encode("ascii") + frame + b"\r\n"
            await asyncio.sleep(frame_delay)
        yield f"--{boundary}--\r\n".encode("ascii")

    return StreamingResponse(
        frame_generator(),
        media_type=f"multipart/x-mixed-replace; boundary={boundary}",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/{sandbox_id}/remote-browser/{session_id}/input",
    response_model=DaytonaRemoteBrowserInputResponse,
)
async def send_daytona_remote_browser_input(
    sandbox_id: str,
    session_id: str,
    request: DaytonaRemoteBrowserInputRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    started_at = time.perf_counter()
    ensure_org_access(current_user, request.organization_id)
    try:
        session = await remote_browser_store.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=request.organization_id,
        )
        if getattr(session, "input_controller_url", None) and getattr(session, "input_controller_token", None):
            try:
                result = await send_sandbox_input_controller(session, request)
            except Exception:
                logger.info(
                    "Daytona sandbox input controller relay failed; falling back to CDP input",
                    exc_info=True,
                    extra={
                        "sandbox_id": sandbox_id,
                        "session_id": session_id,
                        "input_type": request.type,
                    },
                )
                result = None
            if result is not None:
                return DaytonaRemoteBrowserInputResponse(
                    sandbox_id=sandbox_id,
                    organization_id=request.organization_id,
                    session_id=session_id,
                    result=result,
                )
        if request.type == "click":
            result = await session.smart_click(request.x, request.y)
        elif request.type == "hover":
            result = await session.hover(request.x, request.y)
        elif request.type == "scroll":
            result = await session.scroll(request.x, request.y, request.delta_y)
        else:
            result = await session.key(request.key or "", request.text)
    except RemoteBrowserError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    elapsed_ms = (time.perf_counter() - started_at) * 1000
    if elapsed_ms > 350:
        logger.info(
            "Slow Daytona remote browser input",
            extra={
                "sandbox_id": sandbox_id,
                "session_id": session_id,
                "input_type": request.type,
                "elapsed_ms": round(elapsed_ms, 1),
            },
        )

    return DaytonaRemoteBrowserInputResponse(
        sandbox_id=sandbox_id,
        organization_id=request.organization_id,
        session_id=session_id,
        result=result,
    )


async def _get_remote_browser_session_or_404(
    *,
    sandbox_id: str,
    session_id: str,
    organization_id: str,
) -> Any:
    try:
        return await remote_browser_store.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
    except RemoteBrowserError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.post(
    "/{sandbox_id}/remote-browser/{session_id}/agent/run",
    response_model=DaytonaRemoteBrowserAgentRunResponse,
)
async def run_daytona_remote_browser_agent(
    sandbox_id: str,
    session_id: str,
    request: DaytonaRemoteBrowserAgentRunRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=request.organization_id,
        current_user=current_user,
    )
    session = await _get_remote_browser_session_or_404(
        sandbox_id=sandbox_id,
        session_id=session_id,
        organization_id=request.organization_id,
    )
    return await _execute_remote_browser_agent_run(
        sandbox_id=sandbox_id,
        session_id=session_id,
        request=request,
        session=session,
    )


@router.post("/{sandbox_id}/remote-browser/{session_id}/agent/run/stream")
async def stream_daytona_remote_browser_agent(
    sandbox_id: str,
    session_id: str,
    request: DaytonaRemoteBrowserAgentRunRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=request.organization_id,
        current_user=current_user,
    )
    session = await _get_remote_browser_session_or_404(
        sandbox_id=sandbox_id,
        session_id=session_id,
        organization_id=request.organization_id,
    )

    async def event_stream():
        queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def emit(event: str, data: dict[str, Any]) -> None:
            await queue.put(_remote_agent_sse(event, data))

        async def run() -> None:
            try:
                await _execute_remote_browser_agent_run(
                    sandbox_id=sandbox_id,
                    session_id=session_id,
                    request=request,
                    session=session,
                    emit=emit,
                )
            except Exception as exc:
                logger.exception("Daytona remote browser streaming agent failed.")
                await queue.put(_remote_agent_sse("error", {"message": str(exc)}))
            finally:
                await queue.put(None)

        task = asyncio.create_task(run())
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield event
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.delete(
    "/{sandbox_id}/remote-browser/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def close_daytona_remote_browser_session(
    sandbox_id: str,
    session_id: str,
    organization_id: str = Query(..., min_length=1),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=organization_id,
        current_user=current_user,
    )
    try:
        session = await remote_browser_store.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
        await remote_browser_store.close(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
        if session.runtime == "daytona":
            await stop_daytona_remote_browser_controller(
                daytona_demo_service,
                sandbox_id=sandbox_id,
                session_id=session_id,
                port=session.port or remote_browser_cdp_port(),
                input_controller_port=sandbox_input_controller_port(),
            )
    except RemoteBrowserError:
        return None
    return None
