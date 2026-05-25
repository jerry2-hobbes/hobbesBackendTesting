"""FastAPI router that exposes endpoints for the browser voice pipeline."""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, Optional
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, status
from fastapi.websockets import WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError

from voice_pipeline import notifier
from voice_pipeline.agent import PhoneAgentManager
from voice_pipeline.config import phone_config
from voice_pipeline.core.models import (
    PhoneCallSession,
    PhoneCallStartRequest,
    PhoneCallStartResponse,
    VisitorCompanyContext,
)
from voice_pipeline.repository import PostgresCallSessionRepository
from voice_pipeline.services.streaming_orchestrator import StreamingOrchestrator
from voice_pipeline.session import (
    CONNECTIONS_KEY,
    check_and_increment_connections,
    decrement_connections,
    is_essentially_fake_email,
    run_background_research,
)
from voice_pipeline.audio import PipecatVoiceAgent
from voice_pipeline.audio.browser_websocket_serializer import BrowserWebsocketAudioSerializer
from voice_pipeline.audio.pipecat_realtime_voice_agent import PipecatRealtimeVoiceAgent
from common.geo_utils import GeoLocationService
from services.exa_company_research_service import get_exa_company_research_service

logger = logging.getLogger(__name__)
router = APIRouter()

_CONFIG = phone_config
_SESSION_REPOSITORY = PostgresCallSessionRepository()
_AGENT_MANAGER: PhoneAgentManager | None = None

_MAX_CONCURRENT_CALLS = int(os.getenv("MAX_CONNECTIONS_PER_CONTAINER", "100"))
_UVICORN_WORKERS = int(os.getenv("UVICORN_WORKERS", "1"))
EMAIL_CLASSIFICATION_TIMEOUT_SECONDS = float(
    os.getenv("EMAIL_CLASSIFICATION_TIMEOUT_SECONDS", "1.5")
)

# Local fallback counter (used when Redis is unavailable)
_local_connections = 0
_connections_lock = asyncio.Lock()


async def _check_and_increment_connections() -> bool:
    global _local_connections

    from services.redis_service import get_redis
    ok, _local_connections = await check_and_increment_connections(
        get_redis=get_redis,
        max_concurrent_calls=_MAX_CONCURRENT_CALLS,
        uvicorn_workers=_UVICORN_WORKERS,
        local_connections=_local_connections,
        connections_lock=_connections_lock,
    )
    return ok


async def _decrement_connections() -> None:
    """Decrement the connection count."""
    global _local_connections

    from services.redis_service import get_redis
    _local_connections = await decrement_connections(
        get_redis=get_redis,
        local_connections=_local_connections,
        connections_lock=_connections_lock,
    )


def get_agent_manager() -> PhoneAgentManager:
    """Dependency injection helper for the agent manager singleton."""
    global _AGENT_MANAGER  # noqa: PLW0603 - module-level cache
    if _AGENT_MANAGER is None:
        orchestrator = StreamingOrchestrator(
            config=_CONFIG,
            call_session_repository=_SESSION_REPOSITORY,
        )
        _AGENT_MANAGER = PhoneAgentManager(orchestrator)
    return _AGENT_MANAGER


def _is_essentially_fake_email(email_result: Any) -> bool:
    return is_essentially_fake_email(email_result)


async def _run_background_research(
    call_id: str,
    domain: str,
    agent_manager: PhoneAgentManager,
) -> None:
    """Run company research in the background and inject context when done."""
    await run_background_research(
        call_id=call_id,
        domain=domain,
        agent_manager=agent_manager,
        session_repository=_SESSION_REPOSITORY,
        research_service_factory=get_exa_company_research_service,
        logger=logger,
    )


@router.post(
    "/browser/calls/start",
    response_model=PhoneCallStartResponse,
    status_code=status.HTTP_201_CREATED,
)
async def start_browser_call(
    request: Request,
    payload: PhoneCallStartRequest,
    agent_manager: PhoneAgentManager = Depends(get_agent_manager),
) -> PhoneCallStartResponse:
    """Initialise a browser-native voice session."""
    # Check capacity (doesn't reserve a slot, just checks)
    from services.redis_service import get_redis
    redis = get_redis()

    if redis.is_connected:
        current = await redis.get(CONNECTIONS_KEY)
        current_count = int(current) if current else 0
        max_global = _MAX_CONCURRENT_CALLS * _UVICORN_WORKERS
        if current_count >= max_global:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Server at capacity. Please try again shortly.",
            )
    else:
        async with _connections_lock:
            if _local_connections >= _MAX_CONCURRENT_CALLS:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Server at capacity. Please try again shortly.",
                )
    try:
        client_ip = GeoLocationService.extract_client_ip(request)
        country, region, city = await GeoLocationService.get_location_from_ip(client_ip)
        if country or region or city:
            payload.metadata = {
                **(payload.metadata or {}),
                "geo_country": country,
                "geo_region": region,
                "geo_city": city,
            }
    except Exception as exc:
        logger.debug("Failed to enrich geo metadata: %s", exc)

    # Classify email and decide whether to research the visitor's company
    research_domain: Optional[str] = None
    if payload.email:
        try:
            from email_checker.service import validate_email as check_email

            email_result = await asyncio.wait_for(
                check_email(payload.email),
                timeout=EMAIL_CLASSIFICATION_TIMEOUT_SECONDS,
            )
            if _is_essentially_fake_email(email_result):
                logger.info(
                    "Blocking call start for fake email %s (provider_type=%s, valid=%s)",
                    payload.email,
                    email_result.provider_type,
                    email_result.valid,
                )
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Email appears invalid or disposable. Please use a valid work email.",
                )
            if email_result.is_corporate and email_result.valid:
                domain = payload.email.split("@")[1].lower()
                research_domain = domain
                payload.metadata = dict(payload.metadata or {})
                payload.metadata["research_pending"] = True
                payload.metadata["research_domain"] = domain
                logger.info(
                    "Corporate email detected (%s) — will research %s",
                    email_result.provider_type,
                    domain,
                )
            else:
                logger.info(
                    "Non-corporate email (%s) — skipping research",
                    email_result.provider_type,
                )
        except asyncio.TimeoutError:
            logger.warning(
                "Email classification timed out after %.1fs for %s — skipping research",
                EMAIL_CLASSIFICATION_TIMEOUT_SECONDS,
                payload.email,
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Email classification failed: %s — skipping research", exc)

    response = await agent_manager.start_call(payload)
    response.research_pending = bool(research_domain)

    # Spawn background research task for corporate emails
    if research_domain:
        asyncio.create_task(
            _run_background_research(response.call_id, research_domain, agent_manager)
        )

    stream_url = str(request.url_for("phone_browser_stream"))
    if stream_url.startswith("http://"):
        stream_url = "ws://" + stream_url[len("http://") :]
    elif stream_url.startswith("https://"):
        stream_url = "wss://" + stream_url[len("https://") :]
    query_params = {"call_id": response.call_id}
    if payload.organization_id:
        query_params["organization_id"] = payload.organization_id
    qs = urlencode(query_params)
    response.browser_stream_websocket_url = f"{stream_url}?{qs}"
    return response


class MemoryInjectionRequest(BaseModel):
    """Payload to request on-the-fly platform memory injection for a call."""

    query: str = Field(..., description="User question or topic to retrieve relevant memory for")


@router.post("/calls/{call_id}/inject-memory", status_code=status.HTTP_202_ACCEPTED)
async def inject_memory_for_call(
    call_id: UUID,
    payload: MemoryInjectionRequest,
    agent_manager: PhoneAgentManager = Depends(get_agent_manager),
) -> dict:
    """Trigger mid-call memory retrieval and injection based on a query."""
    ok = await agent_manager.inject_memory_for_query(call_id, payload.query)
    return {"injected": ok}


@router.post("/calls/{call_id}/inject-context", status_code=status.HTTP_200_OK)
async def inject_company_context(
    call_id: UUID,
    context: VisitorCompanyContext,
    agent_manager: PhoneAgentManager = Depends(get_agent_manager),
) -> dict:
    """
    Inject company context into a running call and trigger the greeting.

    Writes the context to the shared Postgres session so the voice agent
    (which may be running on a different ECS task) can pick it up via polling.
    Also tries the in-memory agent path as a fast path when on the same task.
    """
    session = await _SESSION_REPOSITORY.get_by_call_id(call_id)
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call {call_id} not found",
        )

    # Persist context into the shared DB session for cross-task polling
    session.visitor_company_context = context
    await _SESSION_REPOSITORY.update_session(session)
    logger.info("Persisted company context for call %s to DB (company=%s)", call_id, context.company_name)

    # Fast path: try the local in-memory agent (works when on the same task)
    await agent_manager.inject_company_context(call_id, context)

    return {"success": True}


@router.post("/calls/{call_id}/skip-research", status_code=status.HTTP_200_OK)
async def skip_research(
    call_id: UUID,
    agent_manager: PhoneAgentManager = Depends(get_agent_manager),
) -> dict:
    """
    Skip research for a call and proceed with generic greeting.

    Sets a flag in the shared Postgres session so the voice agent
    (which may be running on a different ECS task) can pick it up via polling.
    Also tries the in-memory agent path as a fast path when on the same task.
    """
    session = await _SESSION_REPOSITORY.get_by_call_id(call_id)
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call {call_id} not found",
        )

    # Persist skip flag into the shared DB session for cross-task polling
    session.metadata["research_skipped"] = True
    await _SESSION_REPOSITORY.update_session(session)
    logger.info("Persisted research_skipped flag for call %s to DB", call_id)

    # Fast path: try the local in-memory agent (works when on the same task)
    await agent_manager.skip_research(call_id)

    return {"success": True}


@router.post("/calls/{call_id}/end", status_code=status.HTTP_202_ACCEPTED)
async def end_phone_call(
    call_id: UUID,
    agent_manager: PhoneAgentManager = Depends(get_agent_manager),
) -> dict:
    """Clean up a call session."""
    await agent_manager.end_call(call_id)
    return {"status": "ended"}


@router.websocket("/browser-stream", name="phone_browser_stream")
async def browser_media_stream(websocket: WebSocket) -> None:
    agent_manager = get_agent_manager()
    call_id_param = websocket.query_params.get("call_id")
    if not call_id_param:
        await websocket.accept()
        await websocket.close(code=4400, reason="call_id is required")
        return

    try:
        call_id = UUID(call_id_param)
    except ValueError:
        await websocket.accept()
        await websocket.close(code=4400, reason="invalid call_id")
        return

    session = await _SESSION_REPOSITORY.get_by_call_id(call_id)
    if not session:
        await websocket.accept()
        await websocket.close(code=4404, reason="session not found")
        return

    if session.metadata.get("channel") not in {None, "browser"}:
        await websocket.accept()
        await websocket.close(code=4403, reason="session is not a browser channel")
        return

    # Enforce global connection limit (uses Redis when available)
    if not await _check_and_increment_connections():
        await websocket.accept()
        await websocket.close(code=4503, reason="server at capacity")
        return

    serializer = BrowserWebsocketAudioSerializer()

    try:
        await websocket.accept()
        agent_cls = (
            PipecatRealtimeVoiceAgent
            if session.metadata.get("phone_transport") == "realtime-pipecat"
            else PipecatVoiceAgent
        )
        agent = agent_cls(
            websocket=websocket,
            session=session,
            agent_manager=agent_manager,
            serializer=serializer,
        )
        await agent.run()
    except WebSocketDisconnect:
        logger.info("Browser stream websocket disconnected for call %s", call_id_param)
    except Exception as exc:  # pragma: no cover - defensive logging
        logger.exception("Error handling browser media stream: %s", exc)
        try:
            await websocket.close()
        except Exception:
            pass
    finally:
        await _decrement_connections()
