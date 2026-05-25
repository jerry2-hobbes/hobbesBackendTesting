"""Helpers for managing browser voice-session connection capacity."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Awaitable

CONNECTIONS_KEY = "hobbes:connections:total"


async def check_and_increment_connections(
    *,
    get_redis: Callable[[], object],
    max_concurrent_calls: int,
    uvicorn_workers: int,
    local_connections: int,
    connections_lock: asyncio.Lock,
) -> tuple[bool, int]:
    """Reserve capacity for a websocket connection when possible."""
    redis = get_redis()

    if redis.is_connected:
        max_global = max_concurrent_calls * uvicorn_workers
        current = await redis.incr(CONNECTIONS_KEY)

        if current > max_global:
            await redis.decr(CONNECTIONS_KEY)
            return False, local_connections
        return True, local_connections

    async with connections_lock:
        if local_connections >= max_concurrent_calls:
            return False, local_connections
        return True, local_connections + 1


async def decrement_connections(
    *,
    get_redis: Callable[[], object],
    local_connections: int,
    connections_lock: asyncio.Lock,
) -> int:
    """Release capacity reserved for a websocket connection."""
    redis = get_redis()

    if redis.is_connected:
        await redis.decr(CONNECTIONS_KEY)
        return local_connections

    async with connections_lock:
        return max(0, local_connections - 1)
