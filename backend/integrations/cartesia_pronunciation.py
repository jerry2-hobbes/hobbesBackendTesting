"""
Cartesia pronunciation dictionary helpers.
"""

from __future__ import annotations

import os
from typing import Any, Optional

import httpx

_DEFAULT_TIMEOUT = 20.0
_DEFAULT_CARTESIA_BASE_URL = "https://api.cartesia.ai"
_DEFAULT_CARTESIA_VERSION = "2026-03-01"


class CartesiaPronunciationError(Exception):
    """Base error for Cartesia pronunciation dictionary synchronization."""


class CartesiaPronunciationNotFoundError(CartesiaPronunciationError):
    """Raised when an upstream pronunciation dictionary no longer exists."""


def _get_env_str(name: str, default: str) -> str:
    return os.getenv(name, default)


def _get_cartesia_base_url() -> str:
    return _get_env_str("CARTESIA_BASE_URL", _DEFAULT_CARTESIA_BASE_URL).rstrip("/")


def _get_cartesia_version() -> str:
    return _get_env_str("CARTESIA_VERSION", _DEFAULT_CARTESIA_VERSION)


def _get_cartesia_headers() -> dict[str, str]:
    api_key = os.getenv("CARTESIA_API_KEY")
    if not api_key:
        raise CartesiaPronunciationError("Cartesia is not configured")
    return {
        "Authorization": f"Bearer {api_key}",
        "Cartesia-Version": _get_cartesia_version(),
    }


def _extract_dictionary_id(payload: Any) -> Optional[str]:
    if isinstance(payload, dict):
        dict_id = payload.get("id")
        if isinstance(dict_id, str) and dict_id.strip():
            return dict_id.strip()
    return None


async def _request_cartesia(
    method: str,
    path: str,
    *,
    json_payload: Optional[dict[str, Any]] = None,
) -> Any:
    headers = _get_cartesia_headers()
    url = f"{_get_cartesia_base_url()}{path}"

    try:
        async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, follow_redirects=True) as client:
            response = await client.request(method, url, headers=headers, json=json_payload)
    except httpx.HTTPError as exc:
        raise CartesiaPronunciationError("Failed to reach Cartesia") from exc

    if response.status_code == 404:
        raise CartesiaPronunciationNotFoundError("Pronunciation dictionary not found on Cartesia")

    if response.status_code >= 400:
        detail = response.text.strip()
        suffix = f": {detail[:300]}" if detail else ""
        raise CartesiaPronunciationError(f"Cartesia request failed with status {response.status_code}{suffix}")

    if response.status_code == 204:
        return None
    return response.json()


def _to_cartesia_items(entries: list[dict[str, str]]) -> list[dict[str, str]]:
    return [{"text": entry["text"], "alias": entry["alias"]} for entry in entries]


async def create_pronunciation_dict(*, name: str, entries: list[dict[str, str]]) -> str:
    payload = await _request_cartesia(
        "POST",
        "/pronunciation-dicts/",
        json_payload={"name": name, "items": _to_cartesia_items(entries)},
    )
    dict_id = _extract_dictionary_id(payload)
    if not dict_id:
        raise CartesiaPronunciationError("Cartesia dictionary creation returned no id")
    return dict_id


async def update_pronunciation_dict(
    *,
    dict_id: str,
    name: str,
    entries: list[dict[str, str]],
) -> str:
    payload = await _request_cartesia(
        "PATCH",
        f"/pronunciation-dicts/{dict_id}",
        json_payload={"name": name, "items": _to_cartesia_items(entries)},
    )
    updated_dict_id = _extract_dictionary_id(payload)
    if not updated_dict_id:
        raise CartesiaPronunciationError("Cartesia dictionary update returned no id")
    return updated_dict_id
