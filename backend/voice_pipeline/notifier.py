"""
Broadcaster for phone call status/control events.

Uses Redis Pub/Sub for cross-worker message delivery when available,
with fallback to local-only broadcasting.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Dict, Optional, Set

from fastapi import WebSocket

logger = logging.getLogger(__name__)

# Channel prefix for Redis pub/sub
CHANNEL_PREFIX = "hobbes:call:events:"

# Local WebSocket registry (WebSocket objects can't be stored in Redis)
_local_watchers: Dict[str, Set[WebSocket]] = {}
_lock = asyncio.Lock()

# Background task for Redis subscription
_listener_task: Optional[asyncio.Task] = None


async def initialize_notifier() -> None:
    """
    Initialize the notifier's Redis pub/sub listener.

    Call this during application startup to enable cross-worker broadcasts.
    """
    global _listener_task

    from services.redis_service import get_redis
    redis = get_redis()

    if not redis.is_connected:
        logger.info("Redis not connected, notifier using local-only mode")
        return

    if _listener_task is not None:
        logger.warning("Notifier already initialized")
        return

    _listener_task = asyncio.create_task(_listen_for_broadcasts())
    logger.info("Notifier Redis listener started (worker=%s)", redis.worker_id)


async def shutdown_notifier() -> None:
    """Shutdown the notifier's Redis listener."""
    global _listener_task

    if _listener_task is not None:
        _listener_task.cancel()
        try:
            await _listener_task
        except asyncio.CancelledError:
            pass
        _listener_task = None
        logger.info("Notifier Redis listener stopped")


async def _listen_for_broadcasts() -> None:
    """
    Background task that listens for Redis pub/sub messages
    and forwards them to local WebSocket connections.
    """
    from services.redis_service import get_redis
    redis = get_redis()

    pattern = f"{CHANNEL_PREFIX}*"

    try:
        async for message in redis.subscribe(pattern):
            channel = message["channel"]
            data = message["data"]

            # Extract call_id from channel name
            call_id = channel[len(CHANNEL_PREFIX):]

            # Forward to local watchers
            await _send_to_local_watchers(call_id, data)

    except asyncio.CancelledError:
        logger.info("Notifier listener cancelled")
        raise
    except Exception as exc:
        logger.error("Notifier listener error: %s", exc)


async def _send_to_local_watchers(call_id: str, payload: dict) -> None:
    """Send a payload to all local WebSocket watchers for a call."""
    async with _lock:
        watchers = list(_local_watchers.get(call_id, []))

    if not watchers:
        return

    stale: list[WebSocket] = []
    message = json.dumps(payload)

    for ws in watchers:
        try:
            await ws.send_text(message)
        except Exception as exc:
            logger.debug("Failed to deliver to local watcher for call %s: %s", call_id, exc)
            stale.append(ws)

    if stale:
        async with _lock:
            watchers_set = _local_watchers.get(call_id)
            if watchers_set:
                for ws in stale:
                    watchers_set.discard(ws)
                if not watchers_set:
                    _local_watchers.pop(call_id, None)


async def register_watcher(call_id: str, websocket: WebSocket) -> None:
    """Register a websocket connection to receive call events."""
    async with _lock:
        watchers = _local_watchers.setdefault(call_id, set())
        watchers.add(websocket)
    logger.debug("Watcher registered for call %s (%s total)", call_id, len(_local_watchers.get(call_id, [])))


async def unregister_watcher(call_id: str, websocket: WebSocket) -> None:
    """Remove a websocket watcher when it disconnects."""
    async with _lock:
        watchers = _local_watchers.get(call_id)
        if not watchers:
            return
        watchers.discard(websocket)
        if not watchers:
            _local_watchers.pop(call_id, None)
    logger.debug("Watcher removed for call %s", call_id)


async def _publish_payload(call_id: str, payload: dict) -> None:
    """
    Publish a payload via Redis or send directly to local watchers.

    If Redis is connected, publishes to the pub/sub channel (all workers
    including this one will receive it via the listener).
    Otherwise, sends directly to local watchers only.
    """
    from services.redis_service import get_redis
    redis = get_redis()

    if redis.is_connected:
        # Publish to Redis - all workers (including us) will receive via listener
        channel = f"{CHANNEL_PREFIX}{call_id}"
        await redis.publish(channel, payload)
    else:
        # Fallback: send directly to local watchers only
        await _send_to_local_watchers(call_id, payload)


async def broadcast_status(call_id: str, status: str, metadata: Optional[dict] = None) -> None:
    """Emit a status update to all watchers across all workers."""
    payload = {
        "call_id": call_id,
        # Provide both fields so clients can pick whichever they expect.
        "call_session_status": status,
        "status": status,
    }
    if metadata:
        # Strip internal prompt text from client-facing broadcasts
        _INTERNAL_METADATA_KEYS = {"context_pack_context"}
        payload["metadata"] = {k: v for k, v in metadata.items() if k not in _INTERNAL_METADATA_KEYS}
    await _publish_payload(call_id, payload)


async def broadcast_control(call_id: str, action: str, extra: Optional[dict] = None) -> None:
    """Emit a control message (e.g., capture_now) to watchers across all workers."""
    payload = {
        "call_id": call_id,
        "action": action,
    }
    if extra:
        payload.update(extra)
    await _publish_payload(call_id, payload)
