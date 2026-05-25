"""
Cartesia voice catalog and preview endpoints.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from typing import Any, Optional
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from fastapi.responses import Response
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from auth.schemas import UserResponse
from db.repositories.organization_member_repository import OrganizationMemberRepository
from db.repositories.organization_pronunciation_library_repository import (
    OrganizationPronunciationLibraryRepository,
)
from storage.service import storage_service

router = APIRouter(prefix="/api/integrations/cartesia", tags=["Cartesia"])

_DEFAULT_TIMEOUT = 20.0
_VOICE_PAGE_LIMIT = 100
_MAX_VOICE_PAGES = 10
_DEFAULT_CARTESIA_BASE_URL = "https://api.cartesia.ai"
_DEFAULT_CARTESIA_VERSION = "2026-03-01"
_DEFAULT_PREVIEW_TTS_MODEL_ID = "sonic-3"
_DEFAULT_PREVIEW_TTS_SAMPLE_RATE = 44100
_DEFAULT_PREVIEW_TTS_TEXT = (
    "Hi there. This is a preview of what your Hobbes agent will sound like. What do you think?",
)
_DEFAULT_PREVIEW_CACHE_PREFIX = "voice_previews/cartesia"
_DEFAULT_PREVIEW_CACHE_MAX_AGE_SECONDS = 604800


class CartesiaVoiceCatalogItem(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    language: Optional[str] = None
    gender: Optional[str] = None
    is_public: Optional[bool] = None
    preview_available: bool = False


class CartesiaVoiceCatalogResponse(BaseModel):
    voices: list[CartesiaVoiceCatalogItem] = Field(default_factory=list)


def _get_env_int(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return default


def _get_env_str(name: str, default: str) -> str:
    return os.getenv(name, default)


def _get_env_str_nonempty(name: str, default: str) -> str:
    value = _get_env_str(name, default)
    return value.strip() or default


def _get_cartesia_base_url() -> str:
    return _get_env_str("CARTESIA_BASE_URL", _DEFAULT_CARTESIA_BASE_URL)


def _get_cartesia_base_url_for_voices() -> str:
    base_url = _get_cartesia_base_url().strip()
    if base_url.startswith(("http://", "https://")):
        return base_url
    return f"https://{base_url.lstrip('/')}"


def _get_cartesia_version() -> str:
    return _get_env_str("CARTESIA_VERSION", _DEFAULT_CARTESIA_VERSION)


def _get_preview_tts_model_id() -> str:
    return _get_env_str("CARTESIA_PREVIEW_MODEL_ID", _DEFAULT_PREVIEW_TTS_MODEL_ID)


def _get_preview_tts_sample_rate() -> int:
    return _get_env_int("CARTESIA_PREVIEW_SAMPLE_RATE", _DEFAULT_PREVIEW_TTS_SAMPLE_RATE)


def _get_preview_tts_text() -> str:
    return _get_env_str_nonempty("CARTESIA_PREVIEW_TEXT", _DEFAULT_PREVIEW_TTS_TEXT)


def _get_preview_cache_prefix() -> str:
    return _get_env_str_nonempty("CARTESIA_PREVIEW_CACHE_PREFIX", _DEFAULT_PREVIEW_CACHE_PREFIX)


def _get_preview_cache_max_age_seconds() -> int:
    return _get_env_int("CARTESIA_PREVIEW_CACHE_MAX_AGE_SECONDS", _DEFAULT_PREVIEW_CACHE_MAX_AGE_SECONDS)


def _get_cartesia_headers() -> dict[str, str]:
    api_key = os.getenv("CARTESIA_API_KEY")
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Voice preview service is temporarily unavailable",
        )
    return {
        "Authorization": f"Bearer {api_key}",
        "Cartesia-Version": _get_cartesia_version(),
    }


def _extract_voice_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        if isinstance(payload.get("voices"), list):
            return [item for item in payload["voices"] if isinstance(item, dict)]
        if isinstance(payload.get("data"), list):
            return [item for item in payload["data"] if isinstance(item, dict)]
    return []


def _normalize_voice_item(item: dict[str, Any]) -> CartesiaVoiceCatalogItem:
    preview_file_url = item.get("preview_file_url")
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    return CartesiaVoiceCatalogItem(
        id=str(item.get("id", "")),
        name=str(item.get("name") or item.get("display_name") or "Unnamed Voice"),
        description=item.get("description"),
        language=item.get("language") or metadata.get("language"),
        gender=item.get("gender") or metadata.get("gender"),
        is_public=item.get("is_public"),
        preview_available=bool(preview_file_url),
    )


async def _fetch_cartesia_json(url: str, *, params: Optional[dict[str, Any]] = None) -> Any:
    headers = _get_cartesia_headers()
    async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT) as client:
        response = await client.get(url, headers=headers, params=params)
    if response.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Cartesia request failed",
        )
    return response.json()


async def _fetch_all_cartesia_voices() -> list[dict[str, Any]]:
    params: dict[str, Any] = {
        "expand[]": "preview_file_url",
        "limit": _VOICE_PAGE_LIMIT,
    }
    voices: list[dict[str, Any]] = []
    page_count = 0
    starting_after: Optional[str] = None

    while page_count < _MAX_VOICE_PAGES:
        request_params = dict(params)
        if starting_after:
            request_params["starting_after"] = starting_after

        payload = await _fetch_cartesia_json(
            f"{_get_cartesia_base_url_for_voices()}/voices",
            params=request_params,
        )
        page_items = _extract_voice_items(payload)
        has_more = bool(payload.get("has_more")) if isinstance(payload, dict) else False
        if not has_more or not page_items:
            voices.extend([item for item in page_items if item.get("id")])
            break

        last_voice_id = page_items[-1].get("id")
        if not last_voice_id:
            voices.extend([item for item in page_items if item.get("id")])
            break

        next_cursor = str(last_voice_id)
        if next_cursor == starting_after:
            logger.warning("[CARTESIA] Duplicate pagination cursor returned; stopping voice catalog fetch")
            break

        voices.extend([item for item in page_items if item.get("id")])
        starting_after = next_cursor
        page_count += 1

    return voices


def _normalize_preview_emotion(raw_emotion: Optional[str]) -> str:
    emotion = (raw_emotion or "neutral").strip().lower()
    return emotion or "neutral"


def _normalize_preview_speed(raw_speed: float) -> float:
    bounded_speed = max(0.6, min(1.5, raw_speed))
    return round(bounded_speed, 2)


def _build_cache_path(
    *,
    voice_id: str,
    speed: float,
    emotion: str,
    text: str,
    pronunciation_version: Optional[str],
) -> str:
    payload = {
        "voice_id": voice_id,
        "speed": speed,
        "emotion": emotion,
        "text": text,
        "model_id": _get_preview_tts_model_id(),
        "sample_rate": _get_preview_tts_sample_rate(),
        "cartesia_version": _get_cartesia_version(),
        "pronunciation_version": pronunciation_version or "none",
    }
    fingerprint = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"{_get_preview_cache_prefix()}/{voice_id}/{fingerprint}.wav"


def _read_cached_preview(storage_path: str) -> Optional[bytes]:
    try:
        return storage_service.download_file(storage_path)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            return None
        logger.warning(f"[CARTESIA_PREVIEW_CACHE] Non-404 cache read failure for {storage_path}: {exc.detail}")
        return None
    except Exception as exc:
        logger.warning(f"[CARTESIA_PREVIEW_CACHE] Cache read failure for {storage_path}: {exc}")
        return None


def _write_cached_preview(storage_path: str, audio: bytes, content_type: str) -> None:
    try:
        storage_service.supabase.storage.from_(storage_service.bucket_name).upload(
            path=storage_path,
            file=audio,
            file_options={
                "content-type": content_type,
                "cache-control": str(_get_preview_cache_max_age_seconds()),
                "upsert": "true",
            },
        )
    except Exception as exc:
        logger.warning(f"[CARTESIA_PREVIEW_CACHE] Cache write failure for {storage_path}: {exc}")


async def _generate_voice_preview_audio(
    voice_id: str,
    *,
    speed: float,
    emotion: str,
    text: str,
    pronunciation_dict_id: Optional[str] = None,
) -> tuple[bytes, str]:
    headers = _get_cartesia_headers()
    payload = {
        "model_id": _get_preview_tts_model_id(),
        "transcript": text,
        "voice": {
            "mode": "id",
            "id": voice_id,
        },
        "output_format": {
            "container": "wav",
            "encoding": "pcm_f32le",
            "sample_rate": _get_preview_tts_sample_rate(),
        },
        "language": "en",
        "generation_config": {
            "speed": speed,
            "emotion": emotion,
        },
    }
    if pronunciation_dict_id:
        payload["pronunciation_dict_id"] = pronunciation_dict_id

    async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT) as client:
        response = await client.post(
            f"{_get_cartesia_base_url()}/tts/bytes",
            headers=headers,
            json=payload,
        )

    if response.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to generate Cartesia preview audio",
        )

    return response.content, response.headers.get("content-type", "audio/wav")


async def _resolve_pronunciation_context_for_preview(
    *,
    session: AsyncSession,
    current_user: UserResponse,
    organization_id: str,
) -> tuple[Optional[str], Optional[str]]:
    try:
        organization_uuid = UUID(organization_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid organization_id",
        ) from exc

    org_member_repo = OrganizationMemberRepository(session)
    has_access = await org_member_repo.is_user_organization_member(
        user_id=str(current_user.id),
        organization_id=str(organization_uuid),
    )
    if not has_access:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User does not have access to this organization",
        )

    pronunciation_repo = OrganizationPronunciationLibraryRepository(session)
    record = await pronunciation_repo.get_by_organization_id(organization_uuid)
    if record is None:
        return None, None

    dict_id = record.cartesia_dict_id.strip() if isinstance(record.cartesia_dict_id, str) else None
    if not dict_id:
        return None, None

    updated_at = record.updated_at
    pronunciation_version = (
        updated_at.isoformat()
        if isinstance(updated_at, datetime)
        else dict_id
    )
    return dict_id, pronunciation_version


@router.get("/voices", response_model=CartesiaVoiceCatalogResponse)
async def list_cartesia_voices(
    current_user: UserResponse = Depends(get_current_user),
):
    del current_user
    voices = [
        _normalize_voice_item(item)
        for item in await _fetch_all_cartesia_voices()
    ]
    voices.sort(key=lambda voice: voice.name.lower())
    return CartesiaVoiceCatalogResponse(voices=voices)


@router.get("/voices/{voice_id}/preview")
async def get_cartesia_voice_preview(
    voice_id: str = Path(..., min_length=1),
    speed: float = Query(1.0, ge=0.6, le=1.5),
    emotion: str = Query("neutral", min_length=1, max_length=64),
    organization_id: str = Query(..., min_length=1),
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    effective_speed = _normalize_preview_speed(speed)
    effective_emotion = _normalize_preview_emotion(emotion)
    pronunciation_dict_id, pronunciation_version = await _resolve_pronunciation_context_for_preview(
        session=session,
        current_user=current_user,
        organization_id=organization_id,
    )
    effective_text = _get_preview_tts_text()
    cache_path = _build_cache_path(
        voice_id=voice_id,
        speed=effective_speed,
        emotion=effective_emotion,
        text=effective_text,
        pronunciation_version=pronunciation_version,
    )

    cached_audio = _read_cached_preview(cache_path)
    if cached_audio:
        return Response(
            content=cached_audio,
            media_type="audio/wav",
            headers={
                "Cache-Control": "private, max-age=60",
                "X-Cartesia-Preview-Source": "cache",
            },
        )

    preview_source = "generated"
    try:
        generated_audio, media_type = await _generate_voice_preview_audio(
            voice_id,
            speed=effective_speed,
            emotion=effective_emotion,
            text=effective_text,
            pronunciation_dict_id=pronunciation_dict_id,
        )
    except HTTPException:
        # Fallback to Cartesia's native catalog preview if runtime generation fails.
        preview_source = "catalog-fallback"
        voice_payload = await _fetch_cartesia_json(
            f"{_get_cartesia_base_url()}/voices/{voice_id}",
            params={"expand[]": "preview_file_url"},
        )
        preview_url = voice_payload.get("preview_file_url") if isinstance(voice_payload, dict) else None
        if not preview_url:
            raise

        headers = _get_cartesia_headers()
        async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT) as client:
            response = await client.get(preview_url, headers=headers)
        if response.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to load Cartesia preview audio",
            )
        generated_audio = response.content
        media_type = response.headers.get("content-type", "audio/mpeg")

    if preview_source == "generated" and media_type.startswith("audio/"):
        _write_cached_preview(cache_path, generated_audio, media_type)

    return Response(
        content=generated_audio,
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=60",
            "X-Cartesia-Preview-Source": preview_source,
        },
    )
