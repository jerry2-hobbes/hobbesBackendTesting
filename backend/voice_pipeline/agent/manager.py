from __future__ import annotations

"""
Facade responsible for tying together services for the browser voice pipeline.

Uses Redis for cross-worker coordination when available, with fallback to
local-only operation.
"""
import asyncio
import logging
import uuid
from typing import Any, Dict, Optional, TYPE_CHECKING

from voice_pipeline.core.models import (
    PhoneCallStartRequest,
    PhoneCallStartResponse,
    PhoneCallSession,
)
from voice_pipeline.services import StreamingOrchestrator

if TYPE_CHECKING:
    from voice_pipeline.audio import PipecatVoiceAgent

logger = logging.getLogger(__name__)

# Type alias for voice agents
VoiceAgent = "PipecatVoiceAgent"

# Redis key for agent registry
AGENTS_REGISTRY_KEY = "hobbes:agents"
RPC_CHANNEL_PREFIX = "hobbes:rpc:"


class PhoneAgentManager:
    """
    Entry point used by API handlers to manage browser call sessions.

    This layer coordinates agent instances across multiple uvicorn workers
    using Redis for registry and RPC when available.
    """

    def __init__(self, orchestrator: StreamingOrchestrator) -> None:
        self._orchestrator = orchestrator
        # Local agent instances (VoiceAgent objects can't be stored in Redis)
        self._local_agents: Dict[uuid.UUID, VoiceAgent] = {}
        self._media_lock = asyncio.Lock()
        # RPC listener task
        self._rpc_listener: Optional[asyncio.Task] = None

    async def initialize(self) -> None:
        """Initialize the manager's Redis RPC listener."""
        from services.redis_service import get_redis
        redis = get_redis()

        if not redis.is_connected:
            logger.info("Redis not connected, agent manager using local-only mode")
            return

        if self._rpc_listener is not None:
            return

        self._rpc_listener = asyncio.create_task(self._listen_for_rpc())
        logger.info("Agent manager RPC listener started (worker=%s)", redis.worker_id)

    async def shutdown(self) -> None:
        """Shutdown the manager's RPC listener."""
        if self._rpc_listener is not None:
            self._rpc_listener.cancel()
            try:
                await self._rpc_listener
            except asyncio.CancelledError:
                pass
            self._rpc_listener = None

    async def _listen_for_rpc(self) -> None:
        """Listen for RPC requests from other workers."""
        from services.redis_service import get_redis
        redis = get_redis()

        channel = f"{RPC_CHANNEL_PREFIX}{redis.worker_id}"
        pubsub = redis.create_pubsub()
        if pubsub is None:
            logger.warning("Failed to create pubsub for RPC listener")
            return

        try:
            await pubsub.subscribe(channel)
            logger.info("Listening for RPC on channel: %s", channel)

            async for message in pubsub.listen():
                if message["type"] != "message":
                    continue

                try:
                    import json
                    request = json.loads(message["data"])
                    method = request.get("method")
                    payload = request.get("payload", {})
                    response_channel = request.get("response_channel")
                    request_id = request.get("request_id")

                    result = await self._handle_rpc(method, payload)

                    if response_channel and request_id:
                        await redis.respond_rpc(response_channel, request_id, result)

                except Exception as exc:
                    logger.error("RPC handling error: %s", exc)

        except asyncio.CancelledError:
            logger.info("RPC listener cancelled")
            raise
        except Exception as exc:
            logger.error("RPC listener error: %s", exc)
        finally:
            await pubsub.unsubscribe(channel)
            await pubsub.close()

    async def _handle_rpc(self, method: str, payload: dict) -> dict:
        """Handle an incoming RPC request."""
        if method == "inject_memory":
            call_id = uuid.UUID(payload.get("call_id"))
            query = payload.get("query", "")
            success = await self._local_inject_memory(call_id, query)
            return {"success": success}

        elif method == "inject_company_context":
            call_id = uuid.UUID(payload.get("call_id"))
            from voice_pipeline.core.models import VisitorCompanyContext
            context = VisitorCompanyContext(**payload.get("context", {}))
            success = await self._local_inject_company_context(call_id, context)
            return {"success": success}

        elif method == "skip_research":
            call_id = uuid.UUID(payload.get("call_id"))
            success = await self._local_skip_research(call_id)
            return {"success": success}

        else:
            logger.warning("Unknown RPC method: %s", method)
            return {"error": f"Unknown method: {method}"}

    async def start_call(self, request: PhoneCallStartRequest) -> PhoneCallStartResponse:
        """Delegate to the streaming orchestrator."""
        logger.debug("Starting phone call with payload: %s", request)
        return await self._orchestrator.start_call(request)

    async def end_call(self, call_id: uuid.UUID) -> None:
        """Release resources associated with a call."""
        await self._orchestrator.end_call(call_id)

    async def register_media_agent(self, call_id: uuid.UUID, agent: VoiceAgent) -> None:
        """Register the active media agent for a call."""
        from services.redis_service import get_redis
        redis = get_redis()

        async with self._media_lock:
            self._local_agents[call_id] = agent

        # Register in Redis so other workers can find us
        if redis.is_connected:
            await redis.hset(AGENTS_REGISTRY_KEY, str(call_id), redis.worker_id)
            logger.debug("Registered agent for call %s on worker %s", call_id, redis.worker_id)

    async def unregister_media_agent(self, call_id: uuid.UUID, agent: VoiceAgent) -> None:
        """Remove the media agent when the stream ends."""
        from services.redis_service import get_redis
        redis = get_redis()

        async with self._media_lock:
            existing = self._local_agents.get(call_id)
            if existing is agent:
                self._local_agents.pop(call_id, None)

        # Remove from Redis registry
        if redis.is_connected:
            await redis.hdel(AGENTS_REGISTRY_KEY, str(call_id))
            logger.debug("Unregistered agent for call %s", call_id)

    async def _get_local_agent(self, call_id: uuid.UUID) -> Optional[VoiceAgent]:
        """Get a local agent by call ID."""
        async with self._media_lock:
            return self._local_agents.get(call_id)

    async def _get_owning_worker(self, call_id: uuid.UUID) -> Optional[str]:
        """Get the worker ID that owns an agent for a call."""
        from services.redis_service import get_redis
        redis = get_redis()

        if not redis.is_connected:
            return None

        return await redis.hget(AGENTS_REGISTRY_KEY, str(call_id))

    async def _local_inject_memory(self, call_id: uuid.UUID, query: str) -> bool:
        """Inject memory on a local agent."""
        agent = await self._get_local_agent(call_id)
        if not agent:
            return False
        if not hasattr(agent, "inject_memory_for_query"):
            return False
        try:
            return await agent.inject_memory_for_query(query)
        except Exception as exc:
            logger.warning("Memory injection failed for call %s: %s", call_id, exc)
            return False

    async def inject_memory_for_query(self, call_id: uuid.UUID, query: str) -> bool:
        """Ask the active media agent to inject relevant platform memory for a query."""
        from services.redis_service import get_redis
        redis = get_redis()

        # Try local first
        agent = await self._get_local_agent(call_id)
        if agent:
            return await self._local_inject_memory(call_id, query)

        # Forward to owning worker via Redis RPC
        if redis.is_connected:
            owner_id = await self._get_owning_worker(call_id)
            if owner_id and owner_id != redis.worker_id:
                result = await redis.send_rpc(
                    owner_id,
                    "inject_memory",
                    {"call_id": str(call_id), "query": query},
                )
                if result:
                    return result.get("success", False)

        logger.info("No active media agent for call %s; cannot inject memory.", call_id)
        return False

    async def _local_inject_company_context(self, call_id: uuid.UUID, context: "VisitorCompanyContext") -> bool:
        """Inject company context on a local agent."""
        agent = await self._get_local_agent(call_id)
        if not agent:
            return False
        if not hasattr(agent, "inject_company_context"):
            return False
        try:
            await agent.inject_company_context(context)
            logger.info("Successfully injected company context for %s into call %s", context.company_name, call_id)
            return True
        except Exception as exc:
            logger.warning("Company context injection failed for call %s: %s", call_id, exc)
            return False

    async def inject_company_context(self, call_id: uuid.UUID, context: "VisitorCompanyContext") -> bool:
        """
        Inject company context into a running session and trigger the greeting.

        This is called when company research completes after the session has started.
        The agent waits silently until this is called, then sends the greeting with
        full personalization.

        Args:
            call_id: The call session ID
            context: The visitor company context from research

        Returns:
            True if injection succeeded, False otherwise
        """
        from services.redis_service import get_redis
        redis = get_redis()

        # Try local first
        agent = await self._get_local_agent(call_id)
        if agent:
            return await self._local_inject_company_context(call_id, context)

        # Forward to owning worker via Redis RPC
        if redis.is_connected:
            owner_id = await self._get_owning_worker(call_id)
            if owner_id and owner_id != redis.worker_id:
                result = await redis.send_rpc(
                    owner_id,
                    "inject_company_context",
                    {"call_id": str(call_id), "context": context.model_dump()},
                )
                if result:
                    return result.get("success", False)

        logger.info("No active media agent for call %s; cannot inject company context.", call_id)
        return False

    async def _local_skip_research(self, call_id: uuid.UUID) -> bool:
        """Skip research on a local agent."""
        agent = await self._get_local_agent(call_id)
        if not agent:
            return False
        if not hasattr(agent, "skip_research"):
            return False
        try:
            await agent.skip_research()
            logger.info("Successfully skipped research for call %s", call_id)
            return True
        except Exception as exc:
            logger.warning("Research skip failed for call %s: %s", call_id, exc)
            return False

    async def skip_research(self, call_id: uuid.UUID) -> bool:
        """
        Skip company research and trigger generic greeting immediately.

        This is called when the user explicitly skips research. The agent will
        stop waiting for context and proceed with a generic greeting.

        Args:
            call_id: The call session ID

        Returns:
            True if skip succeeded, False otherwise
        """
        from services.redis_service import get_redis
        redis = get_redis()

        # Try local first
        agent = await self._get_local_agent(call_id)
        if agent:
            return await self._local_skip_research(call_id)

        # Forward to owning worker via Redis RPC
        if redis.is_connected:
            owner_id = await self._get_owning_worker(call_id)
            if owner_id and owner_id != redis.worker_id:
                result = await redis.send_rpc(
                    owner_id,
                    "skip_research",
                    {"call_id": str(call_id)},
                )
                if result:
                    return result.get("success", False)

        logger.info("No active media agent for call %s; cannot skip research.", call_id)
        return False
