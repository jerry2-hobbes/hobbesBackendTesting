"""
Anchor Browser integration for managed demo studio sessions.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

FULLSCREEN_LIVE_VIEW_BASE_URL = "https://anchorforge.io/devtools-frontend/inspector-fullscreen.html"


def _env_flag(name: str, default: bool) -> bool:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    return raw_value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value.strip())
    except (TypeError, ValueError):
        return default


def timezone_to_region(timezone: str | None, default_region: str) -> str:
    """Anchor Browser sessions are US-hosted today, so region selection is coarse."""
    if not timezone:
        return default_region
    return default_region


def anchor_headless_enabled() -> bool:
    return _env_flag("ANCHOR_HEADLESS_ENABLED", False)


def anchor_fullscreen_live_view_enabled() -> bool:
    return _env_flag("ANCHOR_FULLSCREEN_LIVE_VIEW_ENABLED", False)


def anchor_session_idle_timeout_minutes() -> int:
    return max(1, _env_int("ANCHOR_SESSION_IDLE_TIMEOUT_MINUTES", 5))


def anchor_session_max_duration_minutes() -> int:
    return max(1, _env_int("ANCHOR_SESSION_MAX_DURATION_MINUTES", 180))


@dataclass(slots=True)
class AnchorSession:
    id: str
    live_view_url: str | None
    cdp_url: str | None
    status: str | None


@dataclass(slots=True)
class AnchorRecording:
    id: str
    file_link: str | None
    is_primary: bool
    suggested_file_name: str | None
    # Timestamp recorded by Anchor when the recording *file* is finalized
    # (i.e. after the session ends and the MP4 is written).  This is NOT
    # the moment Anchor started capturing video — to get that, subtract
    # ``duration_ms`` from ``created_at``.  Verified empirically via the
    # live API.  Optional: older Anchor responses or parse failures leave
    # this as ``None`` and downstream logic degrades gracefully.
    created_at: datetime | None = None
    # Total recording duration in milliseconds, parsed from Anchor's
    # ``duration`` field (which ships as a decimal-seconds string like
    # ``"577.63333"``).  Optional for the same reasons as ``created_at``.
    duration_ms: int | None = None


class AnchorBrowserService:
    """Thin async wrapper around the Anchor Browser HTTP API."""

    def __init__(self):
        self._client: httpx.AsyncClient | None = None

    @property
    def base_url(self) -> str:
        return os.getenv("ANCHOR_BASE_URL", "https://api.anchorbrowser.io").rstrip("/")

    @property
    def default_region(self) -> str:
        return os.getenv("ANCHOR_REGION", "us")

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is not None:
            return self._client

        api_key = os.getenv("ANCHOR_API_KEY")
        if not api_key:
            raise RuntimeError("Missing ANCHOR_API_KEY environment variable.")

        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={
                "anchor-api-key": api_key,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            timeout=30.0,
        )
        logger.info("Anchor Browser client initialized (default_region=%s)", self.default_region)
        return self._client

    async def _request_json(self, method: str, path: str, **kwargs) -> dict:
        client = await self._get_client()
        response = await client.request(method, path, **kwargs)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise RuntimeError(f"Unexpected Anchor Browser response type for {path}: {type(payload).__name__}")
        return payload

    @staticmethod
    def _parse_session(payload: dict) -> AnchorSession:
        data = payload.get("data") or {}
        return AnchorSession(
            id=str(data.get("id") or data.get("session_id") or ""),
            live_view_url=data.get("live_view_url"),
            cdp_url=data.get("cdp_url"),
            status=data.get("status"),
        )

    # ISO 8601 duration regex: ``PT[#H][#M][#[.#]S]`` (hours/minutes/seconds,
    # each optional, at least one present). Used as a fallback when Anchor
    # returns durations in the extended format instead of decimal seconds.
    _ISO_8601_DURATION_RE = re.compile(
        r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?$"
    )

    @staticmethod
    def _parse_iso_datetime(value: object) -> datetime | None:
        """Parse an ISO 8601 datetime string (e.g. ``"2026-04-16T01:26:06.781Z"``).

        Returns ``None`` on any parse failure or non-string input.  Naive
        datetimes are normalized to UTC so downstream arithmetic with
        timezone-aware datetimes does not raise.
        """
        if not isinstance(value, str) or not value:
            return None
        try:
            normalized = value
            if normalized.endswith("Z"):
                normalized = normalized[:-1] + "+00:00"
            parsed = datetime.fromisoformat(normalized)
        except (ValueError, TypeError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed

    @classmethod
    def _parse_duration_ms(cls, value: object) -> int | None:
        """Parse a duration value into milliseconds.

        Accepts:
          - ``int`` / ``float`` — interpreted as decimal seconds
          - numeric string (e.g. ``"577.63333"``) — decimal seconds
          - ISO 8601 duration string (e.g. ``"PT1M23.5S"``)

        Returns ``None`` when the value cannot be parsed (unknown format,
        missing, or non-coercible type).  Callers treat ``None`` as "duration
        unknown" and degrade to safe fallbacks.
        """
        if value is None:
            return None
        if isinstance(value, bool):
            # bool is an int subclass — reject explicitly to avoid silent coercion
            return None
        if isinstance(value, (int, float)):
            seconds = float(value)
            if seconds < 0:
                return None
            return int(seconds * 1000)
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            # Try numeric-string first (the real-world format Anchor sends)
            try:
                seconds = float(stripped)
                if seconds < 0:
                    return None
                return int(seconds * 1000)
            except ValueError:
                pass
            # Fall back to ISO 8601 duration
            match = cls._ISO_8601_DURATION_RE.match(stripped)
            if match:
                hours, minutes, seconds_str = match.groups()
                total_seconds = 0.0
                if hours:
                    total_seconds += int(hours) * 3600
                if minutes:
                    total_seconds += int(minutes) * 60
                if seconds_str:
                    total_seconds += float(seconds_str)
                if total_seconds < 0:
                    return None
                return int(total_seconds * 1000)
        return None

    @classmethod
    def _parse_recordings(cls, payload: dict) -> list[AnchorRecording]:
        data = payload.get("data") or {}
        items = data.get("items") or []
        recordings: list[AnchorRecording] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            recordings.append(
                AnchorRecording(
                    id=str(item.get("id") or ""),
                    file_link=item.get("file_link"),
                    is_primary=bool(item.get("is_primary")),
                    suggested_file_name=item.get("suggested_file_name"),
                    created_at=cls._parse_iso_datetime(item.get("created_at")),
                    duration_ms=cls._parse_duration_ms(item.get("duration")),
                )
            )
        return recordings

    async def create_session(
        self,
        *,
        region: str | None = None,
        initial_url: str | None = None,
    ) -> AnchorSession:
        session_payload: dict[str, object] = {
            "recording": {
                "active": True,
            },
            "timeout": {
                "idle_timeout": anchor_session_idle_timeout_minutes(),
                "max_duration": anchor_session_max_duration_minutes(),
            },
        }
        if initial_url:
            session_payload["initial_url"] = initial_url

        payload = await self._request_json(
            "POST",
            "/v1/sessions",
            json={
                "session": session_payload,
                "browser": {
                    "viewport": {
                        "width": 1920,
                        "height": 1080,
                    },
                    "headless": {
                        "active": anchor_headless_enabled(),
                    },
                },
            },
        )
        session = self._parse_session(payload)
        logger.info("Created Anchor Browser session %s", session.id)
        return session

    async def get_session(self, session_id: str) -> AnchorSession:
        payload = await self._request_json("GET", f"/v1/sessions/{session_id}")
        return self._parse_session(payload)

    async def close_session(self, session_id: str) -> None:
        await self._request_json("DELETE", f"/v1/sessions/{session_id}")
        logger.info("Requested Anchor Browser session end for %s", session_id)

    async def list_recordings(self, session_id: str) -> list[AnchorRecording]:
        payload = await self._request_json("GET", f"/v1/sessions/{session_id}/recordings")
        return self._parse_recordings(payload)

    async def upload_file(
        self,
        session_id: str,
        *,
        filename: str,
        file_bytes: bytes,
        content_type: str,
    ) -> dict:
        """Upload a file to an Anchor Browser session for use with file inputs.

        Uses multipart/form-data (not the default JSON client) because the
        Anchor upload endpoint expects a binary file field.
        """
        api_key = os.getenv("ANCHOR_API_KEY")
        if not api_key:
            raise RuntimeError("Missing ANCHOR_API_KEY environment variable.")

        async with httpx.AsyncClient(
            base_url=self.base_url,
            headers={
                "anchor-api-key": api_key,
                "Accept": "application/json",
            },
            timeout=60.0,
        ) as client:
            response = await client.post(
                f"/v1/sessions/{session_id}/uploads",
                files={"file": (filename, file_bytes, content_type)},
            )
            response.raise_for_status()
            payload = response.json()

        result = payload.get("data", {})
        logger.info(
            "Uploaded file %r to Anchor session %s — response: %s",
            filename,
            session_id,
            result,
        )
        return result


def build_fullscreen_live_view_url(cdp_url: str | None) -> str | None:
    if not cdp_url or not anchor_fullscreen_live_view_enabled():
        return None
    return f"{FULLSCREEN_LIVE_VIEW_BASE_URL}?wss={quote(cdp_url, safe='')}"


anchor_service = AnchorBrowserService()
