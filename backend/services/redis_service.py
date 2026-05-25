"""
Redis service for multi-worker coordination.

Provides a singleton Redis client with connection pooling, pub/sub support,
and atomic operations for cross-worker state management.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from typing import Any, AsyncIterator, Optional

import redis.asyncio as redis
from redis.asyncio.client import PubSub

logger = logging.getLogger(__name__)


class RedisService:
    """
    Singleton Redis client with connection pooling.

    Provides pub/sub messaging and atomic operations for multi-worker
    coordination in uvicorn deployments.
    """

    _instance: Optional[RedisService] = None
    _lock: asyncio.Lock = asyncio.Lock()

    def __init__(self) -> None:
        self._client: Optional[redis.Redis] = None
        self._pubsub: Optional[PubSub] = None
        self._worker_id: str = f"worker-{uuid.uuid4().hex[:8]}"
        self._subscriptions: dict[str, asyncio.Task] = {}
        self._connected: bool = False

    @classmethod
    def get_instance(cls) -> RedisService:
        """Get or create the singleton instance."""
        if cls._instance is None:
            cls._instance = RedisService()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Reset the singleton (for testing)."""
        cls._instance = None

    @property
    def worker_id(self) -> str:
        """Unique identifier for this worker process."""
        return self._worker_id

    @property
    def is_enabled(self) -> bool:
        """Check if Redis is enabled via environment variable."""
        return os.getenv("REDIS_ENABLED", "false").lower() == "true"

    @property
    def is_connected(self) -> bool:
        """Check if Redis is connected."""
        return self._connected and self._client is not None

    async def connect(self) -> bool:
        """
        Initialize Redis connection with connection pooling.

        Returns:
            True if connected successfully, False otherwise.
        """
        if not self.is_enabled:
            logger.info("Redis is disabled (REDIS_ENABLED != true)")
            return False

        if self._connected:
            return True

        async with self._lock:
            if self._connected:
                return True

            host = os.getenv("REDIS_HOST")
            port = int(os.getenv("REDIS_PORT", "6379"))
            auth_token = os.getenv("REDIS_AUTH_TOKEN")

            if not host:
                logger.warning("REDIS_HOST not set, Redis disabled")
                return False

            # Use TLS in production (when auth token is set), skip for local dev
            use_ssl = bool(auth_token)

            try:
                self._client = redis.Redis(
                    host=host,
                    port=port,
                    password=auth_token if auth_token else None,
                    ssl=use_ssl,
                    decode_responses=True,
                    socket_connect_timeout=5,
                    socket_timeout=5,
                    retry_on_timeout=True,
                    health_check_interval=30,
                )

                # Test connection
                await self._client.ping()
                self._connected = True
                logger.info(
                    "Redis connected: host=%s, port=%d, worker_id=%s",
                    host, port, self._worker_id
                )
                return True

            except Exception as exc:
                logger.error("Failed to connect to Redis: %s", exc)
                self._client = None
                return False

    async def close(self) -> None:
        """Close Redis connection and cleanup subscriptions."""
        async with self._lock:
            # Cancel all subscription tasks
            for task in self._subscriptions.values():
                task.cancel()
            self._subscriptions.clear()

            if self._pubsub:
                await self._pubsub.close()
                self._pubsub = None

            if self._client:
                await self._client.close()
                self._client = None

            self._connected = False
            logger.info("Redis connection closed for worker %s", self._worker_id)

    def create_pubsub(self) -> Optional[PubSub]:
        """Create a new PubSub instance for subscriptions."""
        if not self.is_connected:
            return None
        return self._client.pubsub()

    async def publish(self, channel: str, message: dict) -> int:
        """
        Publish a message to a Redis channel.

        Args:
            channel: Channel name to publish to
            message: Dict payload to publish (will be JSON-encoded)

        Returns:
            Number of subscribers that received the message
        """
        if not self.is_connected:
            return 0

        try:
            payload = json.dumps(message)
            return await self._client.publish(channel, payload)
        except Exception as exc:
            logger.error("Failed to publish to channel %s: %s", channel, exc)
            return 0

    async def subscribe(self, pattern: str) -> AsyncIterator[dict]:
        """
        Subscribe to channels matching a pattern.

        Args:
            pattern: Glob pattern for channel names (e.g., "hobbes:call:*")

        Yields:
            Messages received on matching channels with keys:
            - channel: The channel name
            - data: The parsed JSON payload
        """
        if not self.is_connected:
            return

        pubsub = self._client.pubsub()
        try:
            await pubsub.psubscribe(pattern)
            logger.info("Subscribed to pattern: %s", pattern)

            async for message in pubsub.listen():
                if message["type"] == "pmessage":
                    try:
                        data = json.loads(message["data"])
                        yield {
                            "channel": message["channel"],
                            "pattern": message["pattern"],
                            "data": data,
                        }
                    except json.JSONDecodeError as exc:
                        logger.warning("Invalid JSON in message: %s", exc)

        except asyncio.CancelledError:
            logger.info("Subscription cancelled for pattern: %s", pattern)
        except Exception as exc:
            logger.error("Subscription error for pattern %s: %s", pattern, exc)
        finally:
            await pubsub.punsubscribe(pattern)
            await pubsub.close()

    # ─── Atomic Operations ────────────────────────────────────────────────

    async def incr(self, key: str) -> int:
        """Atomically increment a key and return the new value."""
        if not self.is_connected:
            return 0
        try:
            return await self._client.incr(key)
        except Exception as exc:
            logger.error("Failed to incr key %s: %s", key, exc)
            return 0

    async def decr(self, key: str) -> int:
        """Atomically decrement a key and return the new value."""
        if not self.is_connected:
            return 0
        try:
            result = await self._client.decr(key)
            # Ensure we don't go below 0
            if result < 0:
                await self._client.set(key, 0)
                return 0
            return result
        except Exception as exc:
            logger.error("Failed to decr key %s: %s", key, exc)
            return 0

    async def get(self, key: str) -> Optional[str]:
        """Get a string value by key."""
        if not self.is_connected:
            return None
        try:
            return await self._client.get(key)
        except Exception as exc:
            logger.error("Failed to get key %s: %s", key, exc)
            return None

    async def set(
        self,
        key: str,
        value: str,
        ex: Optional[int] = None,
    ) -> bool:
        """Set a string value with optional expiration in seconds."""
        if not self.is_connected:
            return False
        try:
            await self._client.set(key, value, ex=ex)
            return True
        except Exception as exc:
            logger.error("Failed to set key %s: %s", key, exc)
            return False

    async def set_if_not_exists(
        self,
        key: str,
        value: str,
        ex: Optional[int] = None,
    ) -> bool:
        """Set a string value only if the key does not exist."""
        if not self.is_connected:
            return False
        try:
            return bool(await self._client.set(key, value, ex=ex, nx=True))
        except Exception as exc:
            logger.error("Failed to setnx key %s: %s", key, exc)
            return False

    async def delete(self, key: str) -> bool:
        """Delete a key."""
        if not self.is_connected:
            return False
        try:
            await self._client.delete(key)
            return True
        except Exception as exc:
            logger.error("Failed to delete key %s: %s", key, exc)
            return False

    async def delete_if_value(self, key: str, value: str) -> bool:
        """Delete a key only when its current value matches."""
        if not self.is_connected:
            return False
        script = """
if redis.call("get", KEYS[1]) == ARGV[1] then
  return redis.call("del", KEYS[1])
else
  return 0
end
"""
        try:
            return bool(await self._client.eval(script, 1, key, value))
        except Exception as exc:
            logger.error("Failed to delete key %s conditionally: %s", key, exc)
            return False

    # ─── Hash Operations ──────────────────────────────────────────────────

    async def hset(self, key: str, field: str, value: str) -> bool:
        """Set a field in a hash."""
        if not self.is_connected:
            return False
        try:
            await self._client.hset(key, field, value)
            return True
        except Exception as exc:
            logger.error("Failed to hset %s[%s]: %s", key, field, exc)
            return False

    async def hget(self, key: str, field: str) -> Optional[str]:
        """Get a field from a hash."""
        if not self.is_connected:
            return None
        try:
            return await self._client.hget(key, field)
        except Exception as exc:
            logger.error("Failed to hget %s[%s]: %s", key, field, exc)
            return None

    async def hdel(self, key: str, field: str) -> bool:
        """Delete a field from a hash."""
        if not self.is_connected:
            return False
        try:
            await self._client.hdel(key, field)
            return True
        except Exception as exc:
            logger.error("Failed to hdel %s[%s]: %s", key, field, exc)
            return False

    async def hgetall(self, key: str) -> dict[str, str]:
        """Get all fields and values from a hash."""
        if not self.is_connected:
            return {}
        try:
            return await self._client.hgetall(key)
        except Exception as exc:
            logger.error("Failed to hgetall %s: %s", key, exc)
            return {}

    # ─── RPC Support ──────────────────────────────────────────────────────

    async def send_rpc(
        self,
        target_worker: str,
        method: str,
        payload: dict,
        timeout: float = 5.0,
    ) -> Optional[dict]:
        """
        Send an RPC request to a specific worker and wait for response.

        Args:
            target_worker: Worker ID to send to
            method: RPC method name
            payload: Request payload
            timeout: Seconds to wait for response

        Returns:
            Response payload or None if timeout/error
        """
        if not self.is_connected:
            return None

        request_id = uuid.uuid4().hex
        request_channel = f"hobbes:rpc:{target_worker}"
        response_channel = f"hobbes:rpc:response:{request_id}"

        # Subscribe to response channel first
        pubsub = self._client.pubsub()
        try:
            await pubsub.subscribe(response_channel)

            # Send the request
            request = {
                "request_id": request_id,
                "from_worker": self._worker_id,
                "method": method,
                "payload": payload,
                "response_channel": response_channel,
            }
            await self.publish(request_channel, request)

            # Wait for response
            async def wait_for_response():
                async for message in pubsub.listen():
                    if message["type"] == "message":
                        return json.loads(message["data"])

            try:
                result = await asyncio.wait_for(
                    wait_for_response(),
                    timeout=timeout,
                )
                return result
            except asyncio.TimeoutError:
                logger.warning(
                    "RPC timeout: method=%s, target=%s",
                    method, target_worker
                )
                return None

        finally:
            await pubsub.unsubscribe(response_channel)
            await pubsub.close()

    async def respond_rpc(
        self,
        response_channel: str,
        request_id: str,
        result: dict,
    ) -> None:
        """Send an RPC response."""
        if not self.is_connected:
            return

        response = {
            "request_id": request_id,
            "from_worker": self._worker_id,
            "result": result,
        }
        await self.publish(response_channel, response)


# Convenience function for getting the singleton
def get_redis() -> RedisService:
    """Get the Redis service singleton."""
    return RedisService.get_instance()
