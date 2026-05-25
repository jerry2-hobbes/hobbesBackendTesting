"""Daytona launch orchestration for the public Hobbes widget demo."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Literal
from uuid import uuid4

from fastapi import HTTPException, status
from jose import JWTError, jwt
from pydantic import BaseModel, Field

from daytona_demo.customer_recipe_registry import (
    HOBBES_RECIPE_ID,
    build_customer_demo_recipe_launch_plan,
    get_customer_demo_recipe,
)
from daytona_demo.hobbes_recipe import (
    DEFAULT_HOBBES_BACKEND_REPO_URL,
    DEFAULT_HOBBES_FRONTEND_REPO_URL,
)
from daytona_demo.service import DaytonaSandboxError, daytona_demo_service

logger = logging.getLogger(__name__)
_WIDGET_SANDBOX_TOKEN_SCOPE = "daytona_widget_sandbox"
_WIDGET_SANDBOX_TOKEN_ALGORITHM = "HS256"


class WidgetDaytonaLaunchOptions(BaseModel):
    """Public widget launch options for an interactive customer demo sandbox."""

    organization_id: str = Field(..., min_length=1)
    preview_expires_in_seconds: int = Field(3600, ge=60, le=24 * 60 * 60)
    create_timeout_seconds: int = Field(900, ge=10, le=1800)


class WidgetDaytonaLaunchRequest(WidgetDaytonaLaunchOptions):
    """Compatibility request for the public Hobbes widget demo."""

    recipe: Literal["hobbes"] = HOBBES_RECIPE_ID


class WidgetDaytonaLaunchResponse(BaseModel):
    """Launch details needed by the widget to embed the Daytona preview."""

    organization_id: str
    sandbox_id: str
    preview_url: str
    sandbox_access_token: str
    sandbox_access_token_expires_at: int
    launch_mode: Literal["cold", "base_snapshot", "prepared_snapshot"]
    snapshot_id: str | None = None
    setup_skipped: bool = False
    cached: bool = False
    elapsed_seconds: float
    timing: Dict[str, Any] = Field(default_factory=dict)
    phase_timings: list[Dict[str, Any]] = Field(default_factory=list)


class WidgetDaytonaLaunchConfigResponse(BaseModel):
    """Non-secret launch strategy details for the widget startup UI."""

    launch_mode: Literal["cold", "base_snapshot", "prepared_snapshot"]
    snapshot_id: str | None = None
    setup_skipped: bool = False
    frontend_target: Literal["platform", "widget", "custom"]
    frontend_branch: str
    backend_branch: str


_hobbes_widget_launch_lock = asyncio.Lock()
_hobbes_widget_launch_tasks: dict[str, asyncio.Task[WidgetDaytonaLaunchResponse]] = {}


def widget_daytona_launch_enabled() -> bool:
    env = os.getenv("ENV", os.getenv("ENVIRONMENT", "dev")).strip().lower()
    explicit = os.getenv("DAYTONA_WIDGET_LAUNCH_ENABLED", "").strip().lower()
    if explicit in {"1", "true", "yes", "on"}:
        return True
    if explicit in {"0", "false", "no", "off"}:
        return False
    demo_bypass = os.getenv("DAYTONA_DEMO_AUTH_BYPASS", "").strip().lower()
    return env != "prod" and demo_bypass in {"1", "true", "yes", "on"}


def ensure_daytona_widget_launch_configured() -> None:
    if not widget_daytona_launch_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Widget Daytona launch is not enabled.",
        )
    if not (
        os.getenv("DAYTONA_API_KEY")
        or (os.getenv("DAYTONA_JWT_TOKEN") and os.getenv("DAYTONA_ORGANIZATION_ID"))
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "DAYTONA_API_KEY is required for widget sandbox launch. "
                "Alternatively set DAYTONA_JWT_TOKEN and DAYTONA_ORGANIZATION_ID."
            ),
        )
    if not os.getenv("DAYTONA_HOBBES_SNAPSHOT_ID") and not os.getenv("DAYTONA_HOBBES_GITHUB_TOKEN"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "DAYTONA_HOBBES_GITHUB_TOKEN is required for cold widget sandbox launch, "
                "or set DAYTONA_HOBBES_SNAPSHOT_ID for fully prepared snapshot launch."
            ),
        )


def ensure_daytona_widget_organization_allowed(organization_id: str) -> None:
    env = os.getenv("ENV", os.getenv("ENVIRONMENT", "dev")).strip().lower()
    raw_value = os.getenv("DAYTONA_WIDGET_ALLOWED_ORGANIZATION_IDS", "")
    allowed = {item.strip() for item in raw_value.split(",") if item.strip()}

    if not allowed and env != "prod":
        return
    if organization_id in allowed:
        return

    detail = (
        "Widget Daytona launch is not configured for this organization."
        if allowed
        else "DAYTONA_WIDGET_ALLOWED_ORGANIZATION_IDS is required in prod."
    )
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def daytona_demo_bypass_active() -> bool:
    env = os.getenv("ENV", os.getenv("ENVIRONMENT", "dev")).strip().lower()
    raw_value = os.getenv("DAYTONA_DEMO_AUTH_BYPASS", "")
    return env != "prod" and raw_value.strip().lower() in {"1", "true", "yes", "on"}


def _widget_sandbox_token_secret() -> str:
    secret = (
        os.getenv("DAYTONA_WIDGET_SANDBOX_TOKEN_SECRET")
        or os.getenv("JWT_SECRET_KEY")
        or os.getenv("JWT_SECRET")
        or ""
    ).strip()
    if not secret:
        raise RuntimeError(
            "DAYTONA_WIDGET_SANDBOX_TOKEN_SECRET or JWT_SECRET_KEY is required for widget sandbox access tokens."
        )
    return secret


def _widget_sandbox_token_ttl_seconds() -> int:
    raw_value = os.getenv("DAYTONA_WIDGET_SANDBOX_TOKEN_TTL_SECONDS", "14400")
    try:
        ttl = int(raw_value)
    except (TypeError, ValueError):
        ttl = 14400
    return max(300, min(24 * 60 * 60, ttl))


def create_widget_daytona_sandbox_access_token(
    *,
    organization_id: str,
    sandbox_id: str,
) -> tuple[str, int]:
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=_widget_sandbox_token_ttl_seconds())
    expires_at_timestamp = int(expires_at.timestamp())
    payload = {
        "scope": _WIDGET_SANDBOX_TOKEN_SCOPE,
        "organization_id": organization_id,
        "sandbox_id": sandbox_id,
        "iat": int(datetime.now(timezone.utc).timestamp()),
        "exp": expires_at,
    }
    token = jwt.encode(payload, _widget_sandbox_token_secret(), algorithm=_WIDGET_SANDBOX_TOKEN_ALGORITHM)
    return token, expires_at_timestamp


def verify_widget_daytona_sandbox_access_token(
    token: str,
    *,
    organization_id: str | None = None,
    sandbox_id: str | None = None,
) -> dict[str, Any] | None:
    clean_token = token.strip()
    if not clean_token:
        return None
    try:
        payload = jwt.decode(
            clean_token,
            _widget_sandbox_token_secret(),
            algorithms=[_WIDGET_SANDBOX_TOKEN_ALGORITHM],
        )
    except (JWTError, RuntimeError):
        return None

    if payload.get("scope") != _WIDGET_SANDBOX_TOKEN_SCOPE:
        return None
    if organization_id is not None and payload.get("organization_id") != organization_id:
        return None
    if sandbox_id is not None and payload.get("sandbox_id") != sandbox_id:
        return None
    return payload


def widget_daytona_launch_mode() -> Literal["cold", "base_snapshot", "prepared_snapshot"]:
    if os.getenv("DAYTONA_HOBBES_SNAPSHOT_ID"):
        return "prepared_snapshot"
    if os.getenv("DAYTONA_HOBBES_BASE_SNAPSHOT_ID"):
        return "base_snapshot"
    return "cold"


def hobbes_widget_launch_config_response() -> WidgetDaytonaLaunchConfigResponse:
    return widget_recipe_launch_config_response(HOBBES_RECIPE_ID)


def widget_recipe_launch_config_response(recipe_id: str) -> WidgetDaytonaLaunchConfigResponse:
    get_customer_demo_recipe(recipe_id)
    launch_mode = widget_daytona_launch_mode()
    if launch_mode == "prepared_snapshot":
        snapshot_id = os.getenv("DAYTONA_HOBBES_SNAPSHOT_ID")
    elif launch_mode == "base_snapshot":
        snapshot_id = os.getenv("DAYTONA_HOBBES_BASE_SNAPSHOT_ID")
    else:
        snapshot_id = None
    return WidgetDaytonaLaunchConfigResponse(
        launch_mode=launch_mode,
        snapshot_id=snapshot_id,
        setup_skipped=launch_mode == "prepared_snapshot",
        frontend_target=_widget_daytona_frontend_target(),
        frontend_branch=os.getenv("DAYTONA_HOBBES_FRONTEND_BRANCH") or "main",
        backend_branch=os.getenv("DAYTONA_HOBBES_BACKEND_BRANCH") or "daytona_experiments",
    )


async def launch_hobbes_widget_sandbox_deduped(
    request: WidgetDaytonaLaunchRequest,
) -> WidgetDaytonaLaunchResponse:
    return await launch_widget_recipe_sandbox_deduped(
        recipe_id=request.recipe,
        request=request,
    )


async def launch_widget_recipe_sandbox_deduped(
    *,
    recipe_id: str,
    request: WidgetDaytonaLaunchOptions,
) -> WidgetDaytonaLaunchResponse:
    cache_key = f"{recipe_id}:{request.organization_id}"

    async with _hobbes_widget_launch_lock:
        task = _hobbes_widget_launch_tasks.get(cache_key)
        if task is None or task.done():
            task = asyncio.create_task(
                _launch_widget_recipe_sandbox(
                    recipe_id=recipe_id,
                    request=request,
                )
            )
            _hobbes_widget_launch_tasks[cache_key] = task

    try:
        return await task
    finally:
        async with _hobbes_widget_launch_lock:
            if _hobbes_widget_launch_tasks.get(cache_key) is task:
                _hobbes_widget_launch_tasks.pop(cache_key, None)


async def _launch_hobbes_widget_sandbox(
    request: WidgetDaytonaLaunchRequest,
) -> WidgetDaytonaLaunchResponse:
    return await _launch_widget_recipe_sandbox(
        recipe_id=request.recipe,
        request=request,
    )


async def _launch_widget_recipe_sandbox(
    *,
    recipe_id: str,
    request: WidgetDaytonaLaunchOptions,
) -> WidgetDaytonaLaunchResponse:
    started_at = time.monotonic()
    prepared_snapshot_id = os.getenv("DAYTONA_HOBBES_SNAPSHOT_ID")
    base_snapshot_id = os.getenv("DAYTONA_HOBBES_BASE_SNAPSHOT_ID")
    snapshot_id = prepared_snapshot_id or base_snapshot_id
    skip_setup_when_snapshot = bool(prepared_snapshot_id)
    launch_mode = widget_daytona_launch_mode()
    plan = build_customer_demo_recipe_launch_plan(
        recipe_id=recipe_id,
        organization_id=request.organization_id,
        backend_repo_url=_hobbes_backend_repo_url(),
        frontend_repo_url=_hobbes_frontend_repo_url(),
        backend_branch=os.getenv("DAYTONA_HOBBES_BACKEND_BRANCH") or "daytona_experiments",
        frontend_branch=os.getenv("DAYTONA_HOBBES_FRONTEND_BRANCH") or "main",
        github_token=None if skip_setup_when_snapshot else os.getenv("DAYTONA_HOBBES_GITHUB_TOKEN"),
        preview_expires_in_seconds=request.preview_expires_in_seconds,
        create_timeout_seconds=request.create_timeout_seconds,
        public=True,
    )
    sandbox, previews = await daytona_demo_service.launch_from_config(
        organization_id=plan["organization_id"],
        repositories=plan["repositories"],
        file_overlays=[] if skip_setup_when_snapshot else plan.get("file_overlays") or [],
        env_files=plan["env_files"],
        setup_steps=plan["setup_steps"],
        services=plan["services"],
        snapshot_setup_steps=plan.get("snapshot_setup_steps") or [],
        resources=plan.get("resources") or {},
        env_vars=plan["env_vars"],
        name=_widget_daytona_sandbox_name(),
        base_image=plan["base_image"],
        language=plan["language"],
        preview_expires_in_seconds=plan["preview_expires_in_seconds"],
        public=plan["public"],
        create_timeout_seconds=plan["create_timeout_seconds"],
        snapshot_id=snapshot_id,
        skip_setup_when_snapshot=skip_setup_when_snapshot,
    )
    preview = next((item for item in previews if item.service_name == "frontend"), previews[0] if previews else None)
    if preview is None:
        raise DaytonaSandboxError("Widget sandbox launch completed without a frontend preview URL.")
    timing = dict((sandbox.metadata or {}).get("timing") or {})
    phase_timings = _widget_daytona_phase_timings(timing)
    elapsed_seconds = round(time.monotonic() - started_at, 3)
    logger.info(
        "Widget Daytona launch completed for organization %s recipe=%s: mode=%s snapshot=%s setup_skipped=%s elapsed=%ss phases=%s",
        request.organization_id,
        recipe_id,
        launch_mode,
        snapshot_id,
        skip_setup_when_snapshot,
        elapsed_seconds,
        phase_timings,
    )
    sandbox_access_token, sandbox_access_token_expires_at = create_widget_daytona_sandbox_access_token(
        organization_id=request.organization_id,
        sandbox_id=sandbox.sandbox_id,
    )
    return WidgetDaytonaLaunchResponse(
        organization_id=request.organization_id,
        sandbox_id=sandbox.sandbox_id,
        preview_url=preview.url,
        sandbox_access_token=sandbox_access_token,
        sandbox_access_token_expires_at=sandbox_access_token_expires_at,
        launch_mode=launch_mode,
        snapshot_id=snapshot_id,
        setup_skipped=skip_setup_when_snapshot,
        elapsed_seconds=elapsed_seconds,
        timing=timing,
        phase_timings=phase_timings,
    )


def _hobbes_backend_repo_url() -> str:
    return os.getenv("DAYTONA_HOBBES_BACKEND_REPO") or DEFAULT_HOBBES_BACKEND_REPO_URL


def _hobbes_frontend_repo_url() -> str:
    return os.getenv("DAYTONA_HOBBES_FRONTEND_REPO") or DEFAULT_HOBBES_FRONTEND_REPO_URL


def _widget_daytona_frontend_target() -> Literal["platform", "widget", "custom"]:
    repo_url = _hobbes_frontend_repo_url().lower()
    if "hobbesplatform" in repo_url:
        return "platform"
    if "hobbeswidget" in repo_url:
        return "widget"
    return "custom"


def _widget_daytona_phase_timings(timing: Dict[str, Any]) -> list[Dict[str, Any]]:
    phases = [
        ("sandbox_create", "Create sandbox", timing.get("sandbox_create_seconds")),
        ("clone", "Clone repositories", timing.get("clone_seconds")),
        ("env_files", "Write env files", timing.get("env_file_write_seconds")),
        ("file_overlays", "Write file overlays", timing.get("file_overlay_seconds")),
        ("setup", "Run setup", timing.get("setup_seconds")),
        ("snapshot_setup", "Run snapshot setup", timing.get("snapshot_setup_seconds")),
        ("service_start", "Start services", timing.get("service_start_seconds")),
        ("service_readiness", "Wait for services", timing.get("service_readiness_seconds")),
        ("preview_create", "Create preview URL", timing.get("preview_create_seconds")),
    ]
    return [
        {
            "key": key,
            "label": label,
            "seconds": seconds,
        }
        for key, label, seconds in phases
        if seconds is not None
    ]


def _widget_daytona_sandbox_name() -> str:
    return f"hobbes-widget-{uuid4().hex[:10]}"
