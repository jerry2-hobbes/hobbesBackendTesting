"""Realtime voice and WebRTC helpers for Daytona remote browsers."""

from __future__ import annotations

import contextlib
import logging
import os
import re
from typing import Any, Literal

import httpx
from fastapi import HTTPException, status

from .schemas import DaytonaRemoteBrowserVoiceSessionRequest

REALTIME_WEBRTC_URL = "https://api.openai.com/v1/realtime/calls"
_REALTIME_CLIENT_SECRET_URL = "https://api.openai.com/v1/realtime/client_secrets"
logger = logging.getLogger(__name__)


def remote_browser_voice_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "name": "run_browser_action",
            "description": (
                "Control the shared remote browser. For simple controls that do not require seeing the page, "
                "send a structured direct_action so it can execute immediately. For feature demos or page-aware "
                "requests, send a demo_goal so the backend visual agent can observe, reason, and act."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["direct_action", "demo_goal"],
                        "description": (
                            "Use direct_action for scroll, keyboard, and typing requests that do not require "
                            "page understanding. Use demo_goal when the browser must inspect the product UI."
                        ),
                    },
                    "instruction": {
                        "type": "string",
                        "description": (
                            "The original user request or demo goal. Preserve product outcomes such as "
                            "'show me how knowledge gaps works' instead of rewriting them as a click."
                        ),
                    },
                    "direct_action": {
                        "type": "object",
                        "description": "Immediate browser control to execute without another model planning call.",
                        "properties": {
                            "type": {
                                "type": "string",
                                "enum": ["scroll", "key", "type"],
                            },
                            "direction": {
                                "type": "string",
                                "enum": ["up", "down"],
                                "description": "Scroll direction for type=scroll.",
                            },
                            "amount": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": 3000,
                                "description": "Scroll amount in pixels for type=scroll.",
                            },
                            "key": {
                                "type": "string",
                                "description": "Keyboard key for type=key, such as Enter, Escape, ArrowDown, or Tab.",
                            },
                            "text": {
                                "type": "string",
                                "description": "Text to type for type=type.",
                            },
                        },
                        "additionalProperties": False,
                    },
                },
                "required": ["mode", "instruction"],
                "additionalProperties": False,
            },
        }
    ]


def _remote_browser_voice_instructions(
    *,
    sandbox_id: str,
    session_id: str,
    extra_instructions: str | None,
) -> str:
    instructions = [
        "You are a concise voice guide for a live product demo.",
        "The user is watching and can interact with the same remote browser that your tool controls.",
        "For every request about the browser or visible app, call run_browser_action.",
        "Use mode=direct_action for simple controls that do not require page understanding: scroll, Enter/Escape/Tab, arrow keys, or dictated typing.",
        "Use mode=demo_goal for feature walkthroughs, page-aware clicks, or multi-step navigation so the backend visual agent can observe, reason, act, and verify.",
        "Narrate briefly before/after actions using natural AE-style guidance, but do not claim success until the tool result confirms it.",
        "While the backend is working, the client may provide short progress narration; use the final tool result to summarize what the user is now looking at.",
        "Never ask to click destructive, account, billing, logout, save, send, delete, or submit controls unless the user explicitly confirms.",
        f"Sandbox id: {sandbox_id}",
        f"Remote browser session id: {session_id}",
    ]
    if extra_instructions:
        instructions.append(f"Additional instructions: {extra_instructions}")
    return "\n".join(instructions)


def configure_aiortc_video_bitrate(max_bitrate_bps: int) -> None:
    """Raise aiortc's conservative codec bitrate caps for crisp SaaS UI streaming."""

    target = max(250_000, min(12_000_000, int(max_bitrate_bps)))
    with contextlib.suppress(Exception):
        import aiortc.codecs.h264 as h264

        h264.DEFAULT_BITRATE = target
        h264.MAX_BITRATE = max(h264.MAX_BITRATE, target)
    with contextlib.suppress(Exception):
        import aiortc.codecs.vpx as vpx

        vpx.DEFAULT_BITRATE = target
        vpx.MAX_BITRATE = max(vpx.MAX_BITRATE, target)


def _csv_env_values(name: str, *, default: str = "") -> list[str]:
    raw_value = os.getenv(name)
    if raw_value is None:
        raw_value = default
    return [value.strip() for value in raw_value.split(",") if value.strip()]


def filter_webrtc_ice_urls(urls: Any) -> list[str]:
    raw_urls = urls if isinstance(urls, list) else [urls]
    filtered: list[str] = []
    for raw_url in raw_urls:
        url = str(raw_url or "").strip()
        if not url:
            continue
        if re.search(r":53(?:\?|$)", url):
            continue
        filtered.append(url)
    return filtered


def _env_webrtc_ice_servers() -> tuple[list[dict[str, Any]], Literal["env", "default"]]:
    stun_urls = _csv_env_values(
        "DAYTONA_WEBRTC_STUN_URLS",
        default="stun:stun.l.google.com:19302",
    )
    turn_urls = _csv_env_values("DAYTONA_WEBRTC_TURN_URLS")
    ice_servers: list[dict[str, Any]] = []
    if stun_urls:
        ice_servers.append({"urls": stun_urls})
    if turn_urls:
        ice_servers.append(
            {
                "urls": turn_urls,
                "username": os.getenv("DAYTONA_WEBRTC_TURN_USERNAME") or None,
                "credential": os.getenv("DAYTONA_WEBRTC_TURN_CREDENTIAL") or None,
            }
        )
    return ice_servers, "env" if turn_urls else "default"


async def _cloudflare_turn_ice_servers() -> tuple[list[dict[str, Any]], int] | None:
    key_id = os.getenv("CLOUDFLARE_TURN_KEY_ID")
    api_token = os.getenv("CLOUDFLARE_TURN_KEY_API_TOKEN")
    if not key_id or not api_token:
        return None

    ttl = int(os.getenv("CLOUDFLARE_TURN_TTL_SECONDS") or 4 * 60 * 60)
    ttl = max(300, min(24 * 60 * 60, ttl))
    url = (
        "https://rtc.live.cloudflare.com/v1/turn/keys/"
        f"{key_id}/credentials/generate-ice-servers"
    )
    async with httpx.AsyncClient(timeout=8.0) as client:
        response = await client.post(
            url,
            headers={"Authorization": f"Bearer {api_token}"},
            json={"ttl": ttl},
        )
        response.raise_for_status()
    payload = response.json()
    raw_servers = payload.get("iceServers") if isinstance(payload, dict) else None
    if not isinstance(raw_servers, list):
        raise ValueError("Cloudflare TURN response did not include iceServers.")

    ice_servers: list[dict[str, Any]] = []
    for raw_server in raw_servers:
        if not isinstance(raw_server, dict):
            continue
        urls = filter_webrtc_ice_urls(raw_server.get("urls"))
        if not urls:
            continue
        server: dict[str, Any] = {"urls": urls}
        if raw_server.get("username"):
            server["username"] = str(raw_server["username"])
        if raw_server.get("credential"):
            server["credential"] = str(raw_server["credential"])
        ice_servers.append(server)
    if not ice_servers:
        raise ValueError("Cloudflare TURN response did not include usable ICE URLs.")
    return ice_servers, ttl


async def daytona_webrtc_ice_servers() -> tuple[list[dict[str, Any]], Literal["cloudflare", "env", "default"], int | None]:
    try:
        cloudflare_servers = await _cloudflare_turn_ice_servers()
        if cloudflare_servers:
            ice_servers, ttl = cloudflare_servers
            return ice_servers, "cloudflare", ttl
    except Exception:
        logger.exception("Failed to generate Cloudflare TURN ICE servers; falling back to static ICE config")
    ice_servers, source = _env_webrtc_ice_servers()
    return ice_servers, source, None


async def daytona_webrtc_rtc_configuration() -> Any:
    from aiortc import RTCConfiguration, RTCIceServer

    ice_server_dicts, _, _ = await daytona_webrtc_ice_servers()
    ice_servers = []
    for ice_server in ice_server_dicts:
        urls = filter_webrtc_ice_urls(ice_server.get("urls"))
        if not urls:
            continue
        ice_servers.append(
            RTCIceServer(
                urls=urls,
                username=ice_server.get("username") or None,
                credential=ice_server.get("credential") or None,
            )
        )
    return RTCConfiguration(iceServers=ice_servers)


def preferred_video_codecs(codec: str) -> list[Any]:
    if codec == "auto":
        return []
    with contextlib.suppress(Exception):
        from aiortc import RTCRtpSender

        codecs = RTCRtpSender.getCapabilities("video").codecs
        return [
            candidate
            for candidate in codecs
            if candidate.mimeType.lower() == f"video/{codec}".lower()
        ]
    return []


def build_remote_browser_realtime_session_config(
    *,
    sandbox_id: str,
    session_id: str,
    request: DaytonaRemoteBrowserVoiceSessionRequest,
) -> dict[str, Any]:
    return {
        "type": "realtime",
        "model": request.model,
        "instructions": _remote_browser_voice_instructions(
            sandbox_id=sandbox_id,
            session_id=session_id,
            extra_instructions=request.instructions,
        ),
        "output_modalities": ["audio"],
        "audio": {
            "input": {
                "turn_detection": {
                    "type": "semantic_vad",
                    "interrupt_response": True,
                },
            },
            "output": {
                "voice": request.voice,
            },
        },
        "tools": remote_browser_voice_tool_definitions(),
        "tool_choice": "required",
    }


async def create_openai_realtime_client_secret(session_config: dict[str, Any]) -> dict[str, Any]:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="OPENAI_API_KEY is required to create a Daytona voice session.",
        )
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                _REALTIME_CLIENT_SECRET_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={"session": session_config},
            )
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "OpenAI Realtime client secret request failed: status=%s body=%s",
            exc.response.status_code,
            exc.response.text[:500],
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to create OpenAI Realtime client secret.",
        ) from exc
    except httpx.HTTPError as exc:
        logger.exception("OpenAI Realtime client secret request failed.")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to reach OpenAI Realtime API.",
        ) from exc

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="OpenAI Realtime API returned an invalid client secret payload.",
        )
    return payload
