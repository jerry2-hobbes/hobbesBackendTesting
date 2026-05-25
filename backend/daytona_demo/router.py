"""Authenticated API routes for experimental Daytona-backed demo sandboxes."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from auth.schemas import UserResponse
from auth.session_dependency import get_session
from db.repositories.daytona_github_installation_repository import DaytonaGithubInstallationRepository
from db.repositories.daytona_demo_recipe_repository import DaytonaDemoRecipeRepository
from db.repositories.daytona_sandbox_run_repository import DaytonaSandboxRunRepository

from .agent import build_demo_objective, resolve_user_target
from .schemas import (
    DaytonaAgentPolicyConfig,
    DaytonaRemoteBrowserInputRequest,
    DaytonaSandboxLaunchRequest,
    DaytonaSandboxPreviewResponse,
    DaytonaSandboxRunResponse,
    DaytonaRecipeDiagnostics,
    DaytonaRecipeLaunchOptions,
    DaytonaRecipeLaunchRequest,
    DaytonaRecipeLaunchResponse,
    DaytonaRecipePreflightCheck,
    DaytonaRecipePreflightResponse,
    DaytonaRecipePrepareOptions,
    DaytonaRecipePrepareRequest,
    DaytonaRecipePrepareResponse,
    DaytonaRecipePhaseStatus,
    DaytonaSandboxResponse,
    HobbesRepoAnalyzeRequest,
    HobbesRepoAnalyzeResponse,
    HobbesRepoDemoRecipeCreateRequest,
    HobbesGitHubDraftRecipeRequest,
    HobbesGitHubDraftRecipeResponse,
    HobbesGitHubInstallationSyncRequest,
    HobbesGitHubInstallationResponse,
    HobbesGitHubInstallationUpsertRequest,
    HobbesGitHubAppStatusResponse,
    HobbesGitHubInstallUrlResponse,
    HobbesGitHubRepositoriesResponse,
    HobbesRepoDemoRecipeLaunchRequest,
    HobbesRepoDemoRecipeLaunchResponse,
    HobbesRepoDemoRecipeCandidateRequest,
    HobbesRepoDemoRecipeCandidateResponse,
    HobbesRepoDemoRecipeCandidatePromoteRequest,
    HobbesRepoDemoRecipeCandidatePromoteResponse,
    HobbesRepoDemoRecipeCandidateRepairBundleResponse,
    HobbesRepoDemoRecipeCandidateRepairLoopRequest,
    HobbesRepoDemoRecipeCandidateRepairLoopResponse,
    HobbesRepoDemoRecipeCandidateRepairRequest,
    HobbesRepoDemoRecipeCandidateRepairResponse,
    HobbesRepoDemoRecipeCandidateReviewRequest,
    HobbesRepoDemoRecipeCandidateReviewResponse,
    HobbesRepoDemoRecipeCandidateVerifyRequest,
    HobbesRepoDemoRecipeCandidateVerifyResponse,
    HobbesRepoDemoRecipeIndexRequest,
    HobbesRepoDemoRecipeIndexResponse,
    HobbesRepoDemoRecipeResponse,
    HobbesRepoDemoRecipeVerifyRequest,
    HobbesRepoDemoRecipeVerifyResponse,
    HobbesRepoSandboxLaunchRequest,
)
from .code_indexing_client import (
    CodeIndexingClient,
    CodeIndexingClientError,
    CodeIndexingClientNotConfigured,
)
from .codebase_agent_client import (
    CodebaseAgentClient,
    CodebaseAgentClientError,
    CodebaseAgentClientNotConfigured,
)
from .github import GitHubAppError, github_app_service
from .customer_recipe_persistence import CustomerDemoRecipePersistenceService
from .customer_recipe_registry import (
    CustomerDemoRecipeNotFoundError,
    build_customer_demo_recipe_launch_plan,
    get_customer_demo_recipe,
)
from .hobbes_recipe import (
    DEFAULT_HOBBES_BACKEND_REPO_URL,
    DEFAULT_HOBBES_FRONTEND_REPO_URL,
)
from .repo_demo import (
    HobbesConfigError,
    build_daytona_launch_plan,
    load_or_infer_hobbes_config,
    load_or_infer_hobbes_config_from_files,
    parse_hobbes_config_ts,
)
from .route_auth import (
    auth_bypass_enabled as _auth_bypass_enabled,
    ensure_org_access as _ensure_org_access,
    ensure_sandbox_org_access as _ensure_sandbox_org_access,
    get_daytona_demo_user,
    optional_security,
    widget_sandbox_access_payload as _widget_sandbox_access_payload,
)
from . import remote_browser_routes
from . import sandbox_routes
from . import customer_recipe_routes
from .repo_demo_recipe_metadata import (
    build_candidate_metadata_from_repair as _build_candidate_metadata_from_repair,
    candidate_recipe_view as _candidate_recipe_view,
    candidate_string_dict as _candidate_string_dict,
    code_indexing_metadata_from_job as _code_indexing_metadata_from_job,
    preview_url_from_sandbox_verification as _preview_url_from_sandbox_verification,
    recipe_candidate_metadata_from_response as _recipe_candidate_metadata_from_response,
    recipe_candidate_payload as _recipe_candidate_payload,
    recipe_candidate_repair_bundle as _recipe_candidate_repair_bundle,
    recipe_generation_metadata_for_candidate as _recipe_generation_metadata_for_candidate,
    recipe_generation_metadata_for_index_status as _recipe_generation_metadata_for_index_status,
    recipe_indexing_metadata as _recipe_indexing_metadata,
    recipe_requested_by as _recipe_requested_by,
    sandbox_launch_plan_snapshot as _sandbox_launch_plan_snapshot,
    sandbox_verification_failed_metadata as _sandbox_verification_failed_metadata,
    sandbox_verification_metadata_for_candidate as _sandbox_verification_metadata_for_candidate,
    sandbox_verification_passed_metadata as _sandbox_verification_passed_metadata,
    sandbox_verification_queued_metadata as _sandbox_verification_queued_metadata,
    sandbox_verification_running_metadata as _sandbox_verification_running_metadata,
    validate_repaired_candidate_payload as _validate_repaired_candidate_payload,
)
from .repo_demo_workflow import (
    candidate_reviews_for_metadata as _candidate_reviews_for_metadata,
    repo_demo_candidate_review_state as _repo_demo_candidate_review_state,
)
from .repo_demo_sandbox_verification import (
    schedule_recipe_candidate_verification_run as _schedule_recipe_candidate_verification_task,
)
from .repo_demo_repair_loop import (
    ACTIVE_REPAIR_LOOP_STATUSES,
    schedule_recipe_candidate_repair_loop as _schedule_recipe_candidate_repair_loop_task,
)
from .remote_browser import remote_browser_store
from .remote_browser_controller import (
    remote_browser_cdp_port,
    remote_browser_runtime,
    sandbox_input_controller_enabled,
    sandbox_input_controller_port,
    sandbox_input_controller_script,
    send_sandbox_input_controller,
    start_daytona_remote_browser_controller,
    start_sandbox_input_controller,
    stop_daytona_remote_browser_controller,
)
from .remote_browser_realtime import (
    create_openai_realtime_client_secret as _create_openai_realtime_client_secret,
)
from .response_builders import (
    github_installation_to_response as _github_installation_to_response,
    prepare_recipe_response as _prepare_recipe_response,
    recipe_launch_config as _recipe_launch_config,
    recipe_phase_statuses_from_metadata as _recipe_phase_statuses_from_metadata,
    recipe_prepare_phase_statuses_from_metadata as _recipe_prepare_phase_statuses_from_metadata,
    recipe_to_response as _recipe_to_response,
    sandbox_preview_snapshots as _sandbox_preview_snapshots,
    sandbox_run_to_response as _sandbox_run_to_response,
    sandbox_to_response as _to_response,
)
from .service import (
    DaytonaSandboxError,
    DaytonaSandboxSummary,
    daytona_demo_service,
)

router = APIRouter(prefix="/api/daytona/sandboxes", tags=["Daytona Demo"])
router.include_router(customer_recipe_routes.router)
router.include_router(remote_browser_routes.router)
router.include_router(sandbox_routes.router)
HOBBES_RECIPE_GITHUB_REPOSITORIES = [
    "HiHobbes/hobbesBackend",
    "HiHobbes/hobbesPlatform",
]
logger = logging.getLogger(__name__)
# Keep strong references to fire-and-forget tasks until they complete.
_background_tasks: set[asyncio.Task] = set()


def _hobbes_backend_repo_url(override: str | None = None) -> str:
    return (
        override
        or os.getenv("DAYTONA_HOBBES_BACKEND_REPO")
        or DEFAULT_HOBBES_BACKEND_REPO_URL
    )


def _hobbes_frontend_repo_url(override: str | None = None) -> str:
    return (
        override
        or os.getenv("DAYTONA_HOBBES_FRONTEND_REPO")
        or DEFAULT_HOBBES_FRONTEND_REPO_URL
    )


def _ensure_daytona_auth_configured() -> None:
    if os.getenv("DAYTONA_API_KEY"):
        return
    if os.getenv("DAYTONA_JWT_TOKEN") and os.getenv("DAYTONA_ORGANIZATION_ID"):
        return
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=(
            "DAYTONA_API_KEY is required for Daytona recipe prepare/launch. "
            "Alternatively set DAYTONA_JWT_TOKEN and DAYTONA_ORGANIZATION_ID."
        ),
    )


def _parse_int_csv_env(name: str) -> list[int] | None:
    raw_value = os.getenv(name, "").strip()
    if not raw_value:
        return None
    values: list[int] = []
    for item in raw_value.split(","):
        stripped = item.strip()
        if not stripped:
            continue
        try:
            values.append(int(stripped))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{name} must be a comma-separated list of numeric GitHub repository IDs.",
            ) from exc
    return values or None


async def _resolve_hobbes_github_token(request_token: str | None) -> str | None:
    github_token = request_token or os.getenv("DAYTONA_HOBBES_GITHUB_TOKEN")
    if github_token:
        return github_token

    installation_id = os.getenv("DAYTONA_HOBBES_GITHUB_INSTALLATION_ID")
    if not installation_id:
        return None

    try:
        token = await github_app_service.create_installation_clone_token(
            installation_id,
            repository_ids=_parse_int_csv_env("DAYTONA_HOBBES_GITHUB_REPOSITORY_IDS"),
            required_repositories=HOBBES_RECIPE_GITHUB_REPOSITORIES,
        )
    except GitHubAppError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return token.token


def _daytona_auth_configured() -> bool:
    return bool(
        os.getenv("DAYTONA_API_KEY")
        or (os.getenv("DAYTONA_JWT_TOKEN") and os.getenv("DAYTONA_ORGANIZATION_ID"))
    )


async def _submit_recipe_indexing_job(
    *,
    recipe: Any,
    organization_id: str,
    recipe_id: str,
    requested_by: str,
    trigger: str,
    target_ref: str | None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return await CodeIndexingClient().create_repo_index_job(
        repo_url=recipe.repo_url,
        requested_by=requested_by,
        trigger=trigger,
        target_ref=target_ref or getattr(recipe, "branch", None) or "HEAD",
        provider=getattr(recipe, "repo_provider", None),
        default_branch=getattr(recipe, "branch", None),
        installation_id=getattr(recipe, "github_installation_id", None),
        metadata=_recipe_indexing_metadata(
            recipe=recipe,
            organization_id=organization_id,
            recipe_id=recipe_id,
            extra_metadata=metadata,
        ),
    )


def _schedule_recipe_candidate_verification_run(
    *,
    recipe_id: str,
    organization_id: str,
    sandbox_run_id: str,
    preview_expires_in_seconds: int,
    public: bool,
    create_timeout_seconds: int,
    base_image: str,
) -> None:
    _schedule_recipe_candidate_verification_task(
        recipe_id=recipe_id,
        organization_id=organization_id,
        sandbox_run_id=sandbox_run_id,
        preview_expires_in_seconds=preview_expires_in_seconds,
        public=public,
        create_timeout_seconds=create_timeout_seconds,
        base_image=base_image,
        launch_recipe_sandbox=_launch_recipe_sandbox,
        background_tasks=_background_tasks,
        logger=logger,
    )


def _schedule_recipe_candidate_repair_loop(
    *,
    recipe_id: str,
    organization_id: str,
    repair_loop_id: str,
    max_attempts: int,
    preview_expires_in_seconds: int,
    public: bool,
    create_timeout_seconds: int,
    base_image: str,
    metadata: dict[str, Any],
    requested_by_user_id: str | None,
) -> None:
    _schedule_recipe_candidate_repair_loop_task(
        recipe_id=recipe_id,
        organization_id=organization_id,
        repair_loop_id=repair_loop_id,
        max_attempts=max_attempts,
        preview_expires_in_seconds=preview_expires_in_seconds,
        public=public,
        create_timeout_seconds=create_timeout_seconds,
        base_image=base_image,
        metadata=metadata,
        requested_by_user_id=requested_by_user_id,
        launch_recipe_sandbox=_launch_recipe_sandbox,
        codebase_agent_client_factory=CodebaseAgentClient,
        background_tasks=_background_tasks,
        logger=logger,
    )


def _ensure_customer_demo_recipe_registered(recipe_id: str) -> None:
    try:
        get_customer_demo_recipe(recipe_id)
    except CustomerDemoRecipeNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


def _generate_hobbes_snapshot_name(*, backend_branch: str | None, frontend_branch: str | None) -> str:
    raw = f"hobbes-{backend_branch or 'backend'}-{frontend_branch or 'frontend'}-{uuid4().hex[:10]}"
    return re.sub(r"[^a-zA-Z0-9_.-]+", "-", raw).strip("-")[:120]


async def _launch_recipe_sandbox(
    *,
    recipe: Any,
    organization_id: str,
    preview_expires_in_seconds: int,
    public: bool,
    create_timeout_seconds: int,
    base_image: str,
    keep_failed_sandbox: bool = False,
) -> tuple[DaytonaSandboxResponse, dict[str, Any]]:
    plan = build_daytona_launch_plan(
        organization_id=organization_id,
        repo_url=recipe.repo_url,
        branch=recipe.branch,
        config=_recipe_launch_config(recipe),
        package_manager=recipe.package_manager,
        name=None,
        base_image=base_image,
        preview_expires_in_seconds=preview_expires_in_seconds,
        public=public,
        create_timeout_seconds=create_timeout_seconds,
    )
    if getattr(recipe, "repo_provider", None) == "github" and getattr(recipe, "github_installation_id", None):
        clone_auth = await github_app_service.clone_auth_for_repository(
            installation_id=recipe.github_installation_id,
            repository_id=getattr(recipe, "github_repository_id", None),
        )
        for repository in plan["repositories"]:
            repository["auth"] = clone_auth
            repo_full_name = getattr(recipe, "repo_full_name", None)
            if repo_full_name and str(repository.get("repo_url", "")).startswith("git@github.com:"):
                repository["repo_url"] = f"https://github.com/{repo_full_name}.git"
    sandbox, previews = await daytona_demo_service.launch_from_config(
        organization_id=plan["organization_id"],
        repositories=plan["repositories"],
        env_files=plan["env_files"],
        setup_steps=plan["setup_steps"],
        services=plan["services"],
        env_vars=plan["env_vars"],
        name=plan["name"],
        base_image=plan["base_image"],
        language=plan["language"],
        preview_expires_in_seconds=plan["preview_expires_in_seconds"],
        public=plan["public"],
        create_timeout_seconds=plan["create_timeout_seconds"],
        keep_failed_sandbox=keep_failed_sandbox,
    )
    sandbox.metadata["hobbes_config"] = plan["hobbes_config"]
    sandbox.metadata["demo"] = plan["demo"]
    preview_responses = [
        DaytonaSandboxPreviewResponse(
            url=preview.url,
            expires_in_seconds=preview.expires_in_seconds,
            service_name=preview.service_name,
            port=preview.port,
        )
        for preview in previews
    ]
    primary_preview = preview_responses[0] if preview_responses else None
    return _to_response(
        sandbox,
        preview=primary_preview,
        previews=preview_responses,
    ), plan


async def _describe_sandbox_or_502(sandbox_id: str) -> DaytonaSandboxSummary:
    try:
        return await daytona_demo_service.describe_sandbox(sandbox_id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


def _remote_browser_runtime() -> str:
    return remote_browser_runtime()


def _remote_browser_cdp_port() -> int:
    return remote_browser_cdp_port()


def _sandbox_input_controller_enabled() -> bool:
    return sandbox_input_controller_enabled()


def _sandbox_input_controller_port() -> int:
    return sandbox_input_controller_port()


async def _send_sandbox_input_controller(
    session: Any,
    request: DaytonaRemoteBrowserInputRequest,
) -> dict[str, Any]:
    return await send_sandbox_input_controller(session, request)


def _sandbox_input_controller_script() -> str:
    return sandbox_input_controller_script()


async def _stop_daytona_remote_browser_controller(
    *,
    sandbox_id: str,
    session_id: str,
    port: int,
    input_controller_port: int | None = None,
) -> None:
    await stop_daytona_remote_browser_controller(
        daytona_demo_service,
        sandbox_id=sandbox_id,
        session_id=session_id,
        port=port,
        input_controller_port=input_controller_port,
    )


async def _start_daytona_remote_browser_controller(
    *,
    sandbox_id: str,
    session_id: str,
    width: int,
    height: int,
    device_scale_factor: float,
    port: int,
) -> None:
    await start_daytona_remote_browser_controller(
        daytona_demo_service,
        sandbox_id=sandbox_id,
        session_id=session_id,
        width=width,
        height=height,
        device_scale_factor=device_scale_factor,
        port=port,
    )


async def _start_sandbox_input_controller(
    *,
    sandbox_id: str,
    session_id: str,
    cdp_port: int,
    input_controller_port: int,
    token: str,
) -> None:
    await start_sandbox_input_controller(
        daytona_demo_service,
        sandbox_id=sandbox_id,
        session_id=session_id,
        cdp_port=cdp_port,
        input_controller_port=input_controller_port,
        token=token,
    )


async def _remote_browser_route_describe_sandbox_or_502(sandbox_id: str) -> DaytonaSandboxSummary:
    return await _describe_sandbox_or_502(sandbox_id)


async def _remote_browser_route_start_controller(
    _daytona_service: Any,
    **kwargs: Any,
) -> None:
    await _start_daytona_remote_browser_controller(**kwargs)


async def _remote_browser_route_stop_controller(
    _daytona_service: Any,
    **kwargs: Any,
) -> None:
    await _stop_daytona_remote_browser_controller(**kwargs)


async def _remote_browser_route_create_realtime_client_secret(session_config: dict[str, Any]) -> dict[str, Any]:
    return await _create_openai_realtime_client_secret(session_config)


def _customer_recipe_persistence_service_factory() -> CustomerDemoRecipePersistenceService:
    return CustomerDemoRecipePersistenceService()


remote_browser_routes._describe_sandbox_or_502 = _remote_browser_route_describe_sandbox_or_502
remote_browser_routes.start_daytona_remote_browser_controller = _remote_browser_route_start_controller
remote_browser_routes.stop_daytona_remote_browser_controller = _remote_browser_route_stop_controller
remote_browser_routes.create_openai_realtime_client_secret = (
    _remote_browser_route_create_realtime_client_secret
)
sandbox_routes._describe_sandbox_or_502 = _remote_browser_route_describe_sandbox_or_502
customer_recipe_routes.persistence_service_factory = _customer_recipe_persistence_service_factory


@router.post(
    "/launch",
    response_model=DaytonaSandboxResponse,
    status_code=status.HTTP_201_CREATED,
)
async def launch_daytona_demo_sandbox(
    launch_request: DaytonaSandboxLaunchRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    _ensure_org_access(current_user, launch_request.organization_id)
    try:
        if launch_request.repositories:
            sandbox, previews = await daytona_demo_service.launch_from_config(
                organization_id=launch_request.organization_id,
                repositories=[
                    repository.model_dump(mode="json")
                    for repository in launch_request.repositories
                ],
                env_files=[
                    env_file.model_dump(mode="json")
                    for env_file in launch_request.env_files
                ],
                setup_steps=[
                    setup_step.model_dump(mode="json")
                    for setup_step in launch_request.setup_steps
                ],
                services=[
                    service.model_dump(mode="json")
                    for service in launch_request.services
                ],
                env_vars=launch_request.env_vars,
                name=launch_request.name,
                base_image=launch_request.base_image,
                language=launch_request.language,
                auto_stop_interval_minutes=launch_request.auto_stop_interval_minutes,
                auto_archive_interval_minutes=launch_request.auto_archive_interval_minutes,
                auto_delete_interval_minutes=launch_request.auto_delete_interval_minutes,
                preview_expires_in_seconds=launch_request.preview_expires_in_seconds,
                public=launch_request.public,
                create_timeout_seconds=launch_request.create_timeout_seconds,
            )
        else:
            sandbox, preview = await daytona_demo_service.launch_from_repo(
                organization_id=launch_request.organization_id,
                repo_url=str(launch_request.repo_url),
                start_command=str(launch_request.start_command),
                install_command=launch_request.install_command,
                branch=launch_request.branch,
                root_dir=launch_request.root_dir,
                port=launch_request.port,
                env_vars=launch_request.env_vars,
                name=launch_request.name,
                base_image=launch_request.base_image,
                auto_stop_interval_minutes=launch_request.auto_stop_interval_minutes,
                auto_archive_interval_minutes=launch_request.auto_archive_interval_minutes,
                auto_delete_interval_minutes=launch_request.auto_delete_interval_minutes,
                preview_expires_in_seconds=launch_request.preview_expires_in_seconds,
                public=launch_request.public,
                create_timeout_seconds=launch_request.create_timeout_seconds,
                install_timeout_seconds=launch_request.install_timeout_seconds,
                startup_timeout_seconds=launch_request.startup_timeout_seconds,
            )
            previews = [preview]
    except DaytonaSandboxError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    preview_responses = [
        DaytonaSandboxPreviewResponse(
            url=preview.url,
            expires_in_seconds=preview.expires_in_seconds,
            service_name=preview.service_name,
            port=preview.port,
        )
        for preview in previews
    ]
    primary_preview = preview_responses[0] if preview_responses else None
    return _to_response(sandbox, preview=primary_preview, previews=preview_responses)


@router.get(
    "/recipe/preflight",
    response_model=DaytonaRecipePreflightResponse,
)
async def preflight_daytona_demo_recipe(
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    _ensure_org_access(current_user, organization_id)

    checks: list[DaytonaRecipePreflightCheck] = []
    daytona_ready = _daytona_auth_configured()
    checks.append(
        DaytonaRecipePreflightCheck(
            name="daytona_auth",
            status="ready" if daytona_ready else "missing",
            detail=(
                "Daytona auth is configured."
                if daytona_ready
                else "Set DAYTONA_API_KEY, or DAYTONA_JWT_TOKEN plus DAYTONA_ORGANIZATION_ID."
            ),
        )
    )

    snapshot_configured = bool(os.getenv("DAYTONA_HOBBES_SNAPSHOT_ID"))
    checks.append(
        DaytonaRecipePreflightCheck(
            name="snapshot",
            status="ready" if snapshot_configured else "missing",
            detail=(
                "DAYTONA_HOBBES_SNAPSHOT_ID is configured."
                if snapshot_configured
                else "No prepared Hobbes snapshot is configured yet."
            ),
        )
    )

    github_source: Literal["env_token", "github_app", "missing"] = "missing"
    github_ready = False
    if os.getenv("DAYTONA_HOBBES_GITHUB_TOKEN"):
        github_source = "env_token"
        github_ready = True
        checks.append(
            DaytonaRecipePreflightCheck(
                name="github_auth",
                status="ready",
                detail="DAYTONA_HOBBES_GITHUB_TOKEN is configured.",
            )
        )
    else:
        installation_id = os.getenv("DAYTONA_HOBBES_GITHUB_INSTALLATION_ID")
        if installation_id:
            github_source = "github_app"
            try:
                await github_app_service.create_installation_clone_token(
                    installation_id,
                    repository_ids=_parse_int_csv_env("DAYTONA_HOBBES_GITHUB_REPOSITORY_IDS"),
                    required_repositories=HOBBES_RECIPE_GITHUB_REPOSITORIES,
                )
                github_ready = True
                checks.append(
                    DaytonaRecipePreflightCheck(
                        name="github_auth",
                        status="ready",
                        detail=(
                            "DAYTONA_HOBBES_GITHUB_INSTALLATION_ID can read both "
                            "required Hobbes repositories."
                        ),
                    )
                )
            except HTTPException as exc:
                checks.append(
                    DaytonaRecipePreflightCheck(
                        name="github_auth",
                        status="error",
                        detail=str(exc.detail),
                    )
                )
            except GitHubAppError as exc:
                checks.append(
                    DaytonaRecipePreflightCheck(
                        name="github_auth",
                        status="error",
                        detail=str(exc),
                    )
                )
        else:
            checks.append(
                DaytonaRecipePreflightCheck(
                    name="github_auth",
                    status="missing",
                    detail=(
                        "Set DAYTONA_HOBBES_GITHUB_TOKEN or "
                        "DAYTONA_HOBBES_GITHUB_INSTALLATION_ID."
                    ),
                )
            )

    return DaytonaRecipePreflightResponse(
        organization_id=organization_id,
        daytona_auth_configured=daytona_ready,
        github_auth_configured=github_ready,
        github_auth_source=github_source,
        snapshot_configured=snapshot_configured,
        ready_for_prepare=daytona_ready and github_ready,
        ready_for_cold_launch=daytona_ready and github_ready,
        ready_for_snapshot_launch=daytona_ready and snapshot_configured,
        required_repositories=HOBBES_RECIPE_GITHUB_REPOSITORIES,
        checks=checks,
    )


@router.post(
    "/prepare-recipe",
    response_model=DaytonaRecipePrepareResponse,
    status_code=status.HTTP_201_CREATED,
)
async def prepare_daytona_demo_recipe(
    prepare_request: DaytonaRecipePrepareRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    return await _prepare_daytona_demo_recipe(
        recipe_id=prepare_request.recipe,
        prepare_request=prepare_request,
        current_user=current_user,
    )


@router.post(
    "/recipes/{recipe_id}/prepare",
    response_model=DaytonaRecipePrepareResponse,
    status_code=status.HTTP_201_CREATED,
)
async def prepare_customer_demo_recipe(
    recipe_id: str,
    prepare_request: DaytonaRecipePrepareOptions,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    return await _prepare_daytona_demo_recipe(
        recipe_id=recipe_id,
        prepare_request=prepare_request,
        current_user=current_user,
    )


async def _prepare_daytona_demo_recipe(
    *,
    recipe_id: str,
    prepare_request: DaytonaRecipePrepareOptions,
    current_user: UserResponse | None,
) -> DaytonaRecipePrepareResponse:
    _ensure_org_access(current_user, prepare_request.organization_id)
    _ensure_customer_demo_recipe_registered(recipe_id)

    github_token = await _resolve_hobbes_github_token(prepare_request.github_token)
    if not github_token:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "DAYTONA_HOBBES_GITHUB_TOKEN or request github_token is required to prepare "
                "the Hobbes recipe snapshot. Alternatively set "
                "DAYTONA_HOBBES_GITHUB_INSTALLATION_ID for a GitHub App installation "
                "that can read both Hobbes repositories."
            ),
        )
    _ensure_daytona_auth_configured()

    backend_branch = prepare_request.backend_branch or os.getenv("DAYTONA_HOBBES_BACKEND_BRANCH") or "daytona_experiments"
    frontend_branch = prepare_request.frontend_branch or os.getenv("DAYTONA_HOBBES_FRONTEND_BRANCH") or "main"
    snapshot_name = prepare_request.snapshot_name or _generate_hobbes_snapshot_name(
        backend_branch=backend_branch,
        frontend_branch=frontend_branch,
    )
    base_snapshot_id = prepare_request.base_snapshot_id or os.getenv("DAYTONA_HOBBES_BASE_SNAPSHOT_ID")
    plan = build_customer_demo_recipe_launch_plan(
        recipe_id=recipe_id,
        organization_id=prepare_request.organization_id,
        backend_repo_url=_hobbes_backend_repo_url(prepare_request.backend_repo_url),
        frontend_repo_url=_hobbes_frontend_repo_url(prepare_request.frontend_repo_url),
        backend_branch=backend_branch,
        frontend_branch=frontend_branch,
        github_token=github_token,
        base_image=prepare_request.base_image,
        preview_expires_in_seconds=3600,
        public=prepare_request.public,
        create_timeout_seconds=prepare_request.create_timeout_seconds,
    )

    try:
        prepared = await daytona_demo_service.prepare_snapshot_from_config(
            organization_id=plan["organization_id"],
            repositories=plan["repositories"],
            file_overlays=plan.get("file_overlays") or [],
            env_files=plan["env_files"],
            setup_steps=plan["setup_steps"],
            services=plan["services"],
            resources=plan.get("resources") or {},
            env_vars=plan["env_vars"],
            name=f"{snapshot_name}-prepare",
            snapshot_name=snapshot_name,
            base_snapshot_id=base_snapshot_id,
            base_image=plan["base_image"],
            language=plan["language"],
            public=plan["public"],
            create_timeout_seconds=plan["create_timeout_seconds"],
            snapshot_timeout_seconds=prepare_request.snapshot_timeout_seconds,
            delete_sandbox_after_snapshot=prepare_request.delete_sandbox_after_snapshot,
        )
    except DaytonaSandboxError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    metadata = dict(prepared.metadata or {})
    metadata["demo"] = plan["demo"]
    metadata["demo_context"] = plan["demo"]
    metadata["recipe"] = {
        "name": recipe_id,
        "backend_branch": plan["repositories"][0].get("branch"),
        "frontend_branch": plan["repositories"][1].get("branch"),
        "snapshot_name": prepared.snapshot_name,
        "base_snapshot_id": base_snapshot_id,
    }
    timing = metadata.setdefault("timing", {})
    prepare_seconds = float(timing.get("total_prepare_seconds") or 0)
    return DaytonaRecipePrepareResponse(
        snapshot_name=prepared.snapshot_name,
        sandbox_id=prepared.sandbox.sandbox_id,
        phase_statuses=_recipe_prepare_phase_statuses_from_metadata(metadata),
        demo_credentials=plan["demo"]["credentials"],
        demo_context=plan["demo"],
        diagnostics=DaytonaRecipeDiagnostics(
            logs_url=(
                f"/api/daytona/sandboxes/{prepared.sandbox.sandbox_id}/logs"
                f"?organization_id={prepare_request.organization_id}"
            ),
            cold_start_seconds=prepare_seconds,
            snapshot_start_seconds=0,
            launch_mode="prepare",
            sandbox_metadata=metadata,
        ),
    )


@router.post(
    "/launch-from-recipe",
    response_model=DaytonaRecipeLaunchResponse,
    status_code=status.HTTP_201_CREATED,
)
async def launch_daytona_demo_from_recipe(
    launch_request: DaytonaRecipeLaunchRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    return await _launch_daytona_demo_from_recipe(
        recipe_id=launch_request.recipe,
        launch_request=launch_request,
        current_user=current_user,
    )


@router.post(
    "/recipes/{recipe_id}/launch",
    response_model=DaytonaRecipeLaunchResponse,
    status_code=status.HTTP_201_CREATED,
)
async def launch_customer_demo_recipe(
    recipe_id: str,
    launch_request: DaytonaRecipeLaunchOptions,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    return await _launch_daytona_demo_from_recipe(
        recipe_id=recipe_id,
        launch_request=launch_request,
        current_user=current_user,
    )


async def _launch_daytona_demo_from_recipe(
    *,
    recipe_id: str,
    launch_request: DaytonaRecipeLaunchOptions,
    current_user: UserResponse | None,
) -> DaytonaRecipeLaunchResponse:
    _ensure_org_access(current_user, launch_request.organization_id)
    _ensure_customer_demo_recipe_registered(recipe_id)

    prepared_snapshot_id = launch_request.snapshot_id or os.getenv("DAYTONA_HOBBES_SNAPSHOT_ID")
    base_snapshot_id = launch_request.base_snapshot_id or os.getenv("DAYTONA_HOBBES_BASE_SNAPSHOT_ID")
    snapshot_id = prepared_snapshot_id or base_snapshot_id
    skip_setup_when_snapshot = bool(prepared_snapshot_id)
    github_token = launch_request.github_token or os.getenv("DAYTONA_HOBBES_GITHUB_TOKEN")
    if not github_token and not skip_setup_when_snapshot:
        github_token = await _resolve_hobbes_github_token(None)
    if not skip_setup_when_snapshot and not github_token:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "DAYTONA_HOBBES_GITHUB_TOKEN or request github_token is required for "
                "Hobbes recipe launches that clone repositories. Alternatively set "
                "DAYTONA_HOBBES_GITHUB_INSTALLATION_ID for a GitHub App installation "
                "that can read both Hobbes repositories, or provide snapshot_id/"
                "DAYTONA_HOBBES_SNAPSHOT_ID to launch from a fully prepared snapshot "
                "without cloning."
            ),
        )
    _ensure_daytona_auth_configured()
    plan = build_customer_demo_recipe_launch_plan(
        recipe_id=recipe_id,
        organization_id=launch_request.organization_id,
        backend_repo_url=_hobbes_backend_repo_url(launch_request.backend_repo_url),
        frontend_repo_url=_hobbes_frontend_repo_url(launch_request.frontend_repo_url),
        backend_branch=launch_request.backend_branch or os.getenv("DAYTONA_HOBBES_BACKEND_BRANCH") or "daytona_experiments",
        frontend_branch=launch_request.frontend_branch or os.getenv("DAYTONA_HOBBES_FRONTEND_BRANCH") or "main",
        github_token=github_token,
        base_image=launch_request.base_image,
        preview_expires_in_seconds=launch_request.preview_expires_in_seconds,
        public=launch_request.public,
        create_timeout_seconds=launch_request.create_timeout_seconds,
    )

    launched_at = time.monotonic()
    try:
        sandbox, previews = await daytona_demo_service.launch_from_config(
            organization_id=plan["organization_id"],
            repositories=plan["repositories"],
            file_overlays=plan.get("file_overlays") or [],
            env_files=plan["env_files"],
            setup_steps=plan["setup_steps"],
            services=plan["services"],
            snapshot_setup_steps=plan.get("snapshot_setup_steps") or [],
            resources=plan.get("resources") or {},
            env_vars=plan["env_vars"],
            name=plan["name"],
            base_image=plan["base_image"],
            language=plan["language"],
            preview_expires_in_seconds=plan["preview_expires_in_seconds"],
            public=plan["public"],
            create_timeout_seconds=plan["create_timeout_seconds"],
            snapshot_id=snapshot_id,
            skip_setup_when_snapshot=skip_setup_when_snapshot,
        )
    except DaytonaSandboxError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    preview = next((item for item in previews if item.service_name == "frontend"), previews[0] if previews else None)
    if preview is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Hobbes recipe launch completed without a frontend preview URL.",
        )

    metadata = dict(sandbox.metadata or {})
    metadata["demo"] = plan["demo"]
    metadata["recipe"] = {
        "name": recipe_id,
        "backend_branch": plan["repositories"][0].get("branch"),
        "frontend_branch": plan["repositories"][1].get("branch"),
        "snapshot_id": snapshot_id,
        "setup_skipped": skip_setup_when_snapshot,
    }
    metadata["demo_context"] = plan["demo"]
    timing = metadata.setdefault("timing", {})
    cold_start_seconds = float(timing.get("total_seconds") or round(time.monotonic() - launched_at, 3))
    launch_mode = "snapshot" if snapshot_id else "cold"
    return DaytonaRecipeLaunchResponse(
        sandbox_id=sandbox.sandbox_id,
        preview_url=preview.url,
        phase_statuses=_recipe_phase_statuses_from_metadata(metadata),
        demo_credentials=plan["demo"]["credentials"],
        demo_context=plan["demo"],
        diagnostics=DaytonaRecipeDiagnostics(
            logs_url=f"/api/daytona/sandboxes/{sandbox.sandbox_id}/logs?organization_id={launch_request.organization_id}",
            cold_start_seconds=0 if snapshot_id else cold_start_seconds,
            snapshot_start_seconds=cold_start_seconds if snapshot_id else 0,
            launch_mode=launch_mode,
            sandbox_metadata=metadata,
        ),
    )


@router.post(
    "/repo-demo/analyze",
    response_model=HobbesRepoAnalyzeResponse,
)
async def analyze_hobbes_repo_demo(
    analyze_request: HobbesRepoAnalyzeRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    if analyze_request.local_repo_path and not _auth_bypass_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Local repo path analysis is only available when Daytona demo auth bypass is enabled.",
        )
    if analyze_request.organization_id:
        _ensure_org_access(current_user, analyze_request.organization_id)

    try:
        if analyze_request.config_content:
            return HobbesRepoAnalyzeResponse(
                source="config_content",
                config=parse_hobbes_config_ts(analyze_request.config_content),
                detected={},
                warnings=[],
            )
        analysis = load_or_infer_hobbes_config(str(analyze_request.local_repo_path))
    except HobbesConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return HobbesRepoAnalyzeResponse(**analysis)


@router.post(
    "/repo-demo/launch",
    response_model=DaytonaSandboxResponse,
    status_code=status.HTTP_201_CREATED,
)
async def launch_hobbes_repo_demo(
    launch_request: HobbesRepoSandboxLaunchRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    _ensure_org_access(current_user, launch_request.organization_id)

    try:
        config = launch_request.config
        if config is None and launch_request.config_content:
            config = parse_hobbes_config_ts(launch_request.config_content)
        if config is None:
            raise HobbesConfigError("config or config_content is required.")

        plan = build_daytona_launch_plan(
            organization_id=launch_request.organization_id,
            repo_url=launch_request.repo_url,
            branch=launch_request.branch,
            config=config,
            package_manager=launch_request.package_manager,
            name=launch_request.name,
            base_image=launch_request.base_image,
            preview_expires_in_seconds=launch_request.preview_expires_in_seconds,
            public=launch_request.public,
            create_timeout_seconds=launch_request.create_timeout_seconds,
        )
        sandbox, previews = await daytona_demo_service.launch_from_config(
            organization_id=plan["organization_id"],
            repositories=plan["repositories"],
            env_files=plan["env_files"],
            setup_steps=plan["setup_steps"],
            services=plan["services"],
            env_vars=plan["env_vars"],
            name=plan["name"],
            base_image=plan["base_image"],
            language=plan["language"],
            preview_expires_in_seconds=plan["preview_expires_in_seconds"],
            public=plan["public"],
            create_timeout_seconds=plan["create_timeout_seconds"],
        )
    except HobbesConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except DaytonaSandboxError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    sandbox.metadata["hobbes_config"] = plan["hobbes_config"]
    sandbox.metadata["demo"] = plan["demo"]
    preview_responses = [
        DaytonaSandboxPreviewResponse(
            url=preview.url,
            expires_in_seconds=preview.expires_in_seconds,
            service_name=preview.service_name,
            port=preview.port,
        )
        for preview in previews
    ]
    primary_preview = preview_responses[0] if preview_responses else None
    return _to_response(sandbox, preview=primary_preview, previews=preview_responses)


@router.post(
    "/repo-demo/recipes",
    response_model=HobbesRepoDemoRecipeResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_hobbes_repo_demo_recipe(
    create_request: HobbesRepoDemoRecipeCreateRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, create_request.organization_id)
    try:
        config = create_request.config
        if config is None and create_request.config_content:
            config = parse_hobbes_config_ts(create_request.config_content)
        if config is None:
            raise HobbesConfigError("config or config_content is required.")

        repo = DaytonaDemoRecipeRepository(session)
        recipe = await repo.create_recipe(
            organization_id=create_request.organization_id,
            created_by_user_id=getattr(current_user, "id", None) if current_user else None,
            name=create_request.name,
            repo_provider=create_request.repo_provider,
            repo_url=create_request.repo_url,
            repo_full_name=create_request.repo_full_name,
            github_installation_id=create_request.github_installation_id,
            github_repository_id=create_request.github_repository_id,
            branch=create_request.branch,
            root_dir=create_request.root_dir,
            package_manager=create_request.package_manager,
            config=config,
            env_template=create_request.env_template,
            demo=create_request.demo,
            metadata=create_request.metadata,
        )
    except HobbesConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return _recipe_to_response(recipe)


@router.get("/repo-demo/recipes", response_model=list[HobbesRepoDemoRecipeResponse])
async def list_hobbes_repo_demo_recipes(
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, organization_id)
    repo = DaytonaDemoRecipeRepository(session)
    recipes = await repo.list_for_org(organization_id)
    return [_recipe_to_response(recipe) for recipe in recipes]


@router.get("/repo-demo/recipes/{recipe_id}", response_model=HobbesRepoDemoRecipeResponse)
async def get_hobbes_repo_demo_recipe(
    recipe_id: str,
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, organization_id)
    repo = DaytonaDemoRecipeRepository(session)
    recipe = await repo.get_for_org(recipe_id=recipe_id, organization_id=organization_id)
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )
    return _recipe_to_response(recipe)


@router.post(
    "/repo-demo/recipes/{recipe_id}/index",
    response_model=HobbesRepoDemoRecipeIndexResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def index_hobbes_repo_demo_recipe(
    recipe_id: str,
    index_request: HobbesRepoDemoRecipeIndexRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, index_request.organization_id)
    repo = DaytonaDemoRecipeRepository(session)
    recipe = await repo.get_for_org(
        recipe_id=recipe_id,
        organization_id=index_request.organization_id,
    )
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )

    requested_by = index_request.requested_by or _recipe_requested_by(current_user)
    trigger = index_request.trigger or "repo_demo_recipe"

    try:
        indexing_job = await _submit_recipe_indexing_job(
            recipe=recipe,
            organization_id=index_request.organization_id,
            recipe_id=recipe_id,
            requested_by=requested_by,
            trigger=trigger,
            target_ref=index_request.target_ref,
            metadata=index_request.metadata,
        )
    except CodeIndexingClientNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except CodeIndexingClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
    now = datetime.now(timezone.utc).isoformat()
    recipe_metadata["code_indexing"] = _code_indexing_metadata_from_job(
        indexing_job,
        trigger=trigger,
        submitted_at=now,
    )
    recipe_metadata["recipe_generation"] = _recipe_generation_metadata_for_index_status(
        current=recipe_metadata.get("recipe_generation")
        if isinstance(recipe_metadata.get("recipe_generation"), dict)
        else None,
        code_indexing=recipe_metadata["code_indexing"],
        updated_at=now,
    )
    recipe.metadata_json = recipe_metadata
    recipe_response = _recipe_to_response(recipe)
    await session.commit()

    return HobbesRepoDemoRecipeIndexResponse(
        recipe=recipe_response,
        indexing_job=indexing_job,
    )


@router.get(
    "/repo-demo/recipes/{recipe_id}/index",
    response_model=HobbesRepoDemoRecipeIndexResponse,
)
async def get_hobbes_repo_demo_recipe_index_status(
    recipe_id: str,
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, organization_id)
    repo = DaytonaDemoRecipeRepository(session)
    recipe = await repo.get_for_org(recipe_id=recipe_id, organization_id=organization_id)
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )

    recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
    code_indexing_metadata = dict(recipe_metadata.get("code_indexing") or {})
    job_id = code_indexing_metadata.get("job_id")
    if not isinstance(job_id, str) or not job_id.strip():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No code indexing job has been submitted for this recipe.",
        )

    try:
        indexing_job = await CodeIndexingClient().get_repo_index_job(job_id.strip())
    except CodeIndexingClientNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except CodeIndexingClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    refreshed_code_indexing_metadata = {
        **code_indexing_metadata,
        "job_id": indexing_job.get("id") or job_id,
        "status": indexing_job.get("status"),
        "repo_index_id": indexing_job.get("repo_index_id"),
        "last_checked_at": datetime.now(timezone.utc).isoformat(),
    }
    if indexing_job.get("completed_at"):
        refreshed_code_indexing_metadata["completed_at"] = indexing_job.get("completed_at")
    else:
        refreshed_code_indexing_metadata.pop("completed_at", None)
    if indexing_job.get("error_code") or indexing_job.get("error_message"):
        refreshed_code_indexing_metadata["error_code"] = indexing_job.get("error_code")
        refreshed_code_indexing_metadata["error_message"] = indexing_job.get("error_message")
    else:
        refreshed_code_indexing_metadata.pop("error_code", None)
        refreshed_code_indexing_metadata.pop("error_message", None)

    metadata_changed = refreshed_code_indexing_metadata != code_indexing_metadata
    if metadata_changed:
        recipe_metadata["code_indexing"] = refreshed_code_indexing_metadata
    if (
        metadata_changed
        or "recipe_generation" in recipe_metadata
    ):
        previous_generation_metadata = recipe_metadata.get("recipe_generation")
        recipe_metadata["recipe_generation"] = _recipe_generation_metadata_for_index_status(
            current=recipe_metadata.get("recipe_generation")
            if isinstance(recipe_metadata.get("recipe_generation"), dict)
            else None,
            code_indexing=refreshed_code_indexing_metadata,
            updated_at=refreshed_code_indexing_metadata["last_checked_at"],
        )
        metadata_changed = metadata_changed or recipe_metadata.get("recipe_generation") != previous_generation_metadata
        recipe.metadata_json = recipe_metadata
    recipe_response = _recipe_to_response(recipe)
    if metadata_changed:
        await session.commit()

    return HobbesRepoDemoRecipeIndexResponse(
        recipe=recipe_response,
        indexing_job=indexing_job,
    )


@router.post(
    "/repo-demo/recipes/{recipe_id}/recipe-candidate",
    response_model=HobbesRepoDemoRecipeCandidateResponse,
)
async def create_hobbes_repo_demo_recipe_candidate(
    recipe_id: str,
    candidate_request: HobbesRepoDemoRecipeCandidateRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, candidate_request.organization_id)
    repo = DaytonaDemoRecipeRepository(session)
    recipe = await repo.get_for_org(
        recipe_id=recipe_id,
        organization_id=candidate_request.organization_id,
    )
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )

    recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
    code_indexing_metadata = dict(recipe_metadata.get("code_indexing") or {})
    repo_index_id = code_indexing_metadata.get("repo_index_id")
    if (
        str(code_indexing_metadata.get("status") or "").lower() != "complete"
        or not isinstance(repo_index_id, str)
        or not repo_index_id.strip()
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Code indexing must be complete before generating a recipe candidate.",
        )

    existing_candidate = recipe_metadata.get("recipe_candidate")
    if (
        isinstance(existing_candidate, dict)
        and not candidate_request.force
        and existing_candidate.get("repo_index_id") == repo_index_id
    ):
        return HobbesRepoDemoRecipeCandidateResponse(
            recipe=_recipe_to_response(recipe),
            recipe_candidate=existing_candidate,
        )

    try:
        candidate_response = await CodeIndexingClient().create_recipe_candidate(
            repo_index_id=repo_index_id.strip(),
            metadata={
                **candidate_request.metadata,
                "source": "hobbes_backend_repo_demo_recipe_candidate",
                "organization_id": candidate_request.organization_id,
                "recipe_id": recipe_id,
                "repo_provider": getattr(recipe, "repo_provider", None),
                "repo_full_name": getattr(recipe, "repo_full_name", None),
                "root_dir": getattr(recipe, "root_dir", None),
            },
        )
    except CodeIndexingClientNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except CodeIndexingClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    now = datetime.now(timezone.utc).isoformat()
    recipe_candidate = _recipe_candidate_metadata_from_response(
        candidate_response,
        recipe_id=recipe_id,
        generated_at=now,
    )
    recipe_metadata["recipe_candidate"] = recipe_candidate
    recipe_metadata["recipe_generation"] = _recipe_generation_metadata_for_candidate(
        current=recipe_metadata.get("recipe_generation")
        if isinstance(recipe_metadata.get("recipe_generation"), dict)
        else None,
        recipe_candidate=recipe_candidate,
        updated_at=now,
    )
    recipe_metadata["sandbox_verification"] = _sandbox_verification_metadata_for_candidate(
        recipe=recipe,
        recipe_candidate=recipe_candidate,
        updated_at=now,
    )
    recipe.metadata_json = recipe_metadata
    recipe_response = await _prepare_recipe_response(session, recipe)
    await session.commit()
    return HobbesRepoDemoRecipeCandidateResponse(
        recipe=recipe_response,
        recipe_candidate=recipe_candidate,
    )


@router.post(
    "/repo-demo/recipes/{recipe_id}/recipe-candidate/verify",
    response_model=HobbesRepoDemoRecipeCandidateVerifyResponse,
)
async def verify_hobbes_repo_demo_recipe_candidate(
    recipe_id: str,
    verify_request: HobbesRepoDemoRecipeCandidateVerifyRequest,
    response: Response,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, verify_request.organization_id)
    repo = DaytonaDemoRecipeRepository(session)
    sandbox_run_repo = DaytonaSandboxRunRepository(session)
    recipe = await repo.get_for_org(
        recipe_id=recipe_id,
        organization_id=verify_request.organization_id,
    )
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )

    recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
    recipe_candidate, candidate_payload = _recipe_candidate_payload(recipe_metadata)
    if verify_request.candidate_id and recipe_candidate.get("id") != verify_request.candidate_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Requested candidate_id does not match the current recipe candidate.",
        )

    existing_verification = recipe_metadata.get("sandbox_verification")
    if verify_request.async_verification and isinstance(existing_verification, dict):
        existing_run_id = existing_verification.get("sandbox_run_id")
        if (
            existing_verification.get("candidate_id") == recipe_candidate.get("id")
            and existing_verification.get("status") in {"queued", "running"}
            and existing_run_id
        ):
            existing_run = await sandbox_run_repo.get_for_org(
                run_id=str(existing_run_id),
                organization_id=verify_request.organization_id,
            )
            if existing_run and existing_run.status in {"queued", "creating", "running"}:
                response.status_code = status.HTTP_202_ACCEPTED
                return HobbesRepoDemoRecipeCandidateVerifyResponse(
                    recipe=_recipe_to_response(recipe),
                    recipe_candidate=recipe_candidate,
                    sandbox_verification=existing_verification,
                    sandbox_run=_sandbox_run_to_response(existing_run),
                    sandbox=None,
                )

    if verify_request.async_verification:
        queued = datetime.now(timezone.utc)
        queued_at = queued.isoformat()
        sandbox_run = await sandbox_run_repo.create_run(
            organization_id=verify_request.organization_id,
            recipe_id=recipe_id,
            created_by_user_id=getattr(current_user, "id", None) if current_user else None,
            run_type="verification",
            status="queued",
            candidate_id=recipe_candidate.get("id"),
            repo_index_id=recipe_candidate.get("repo_index_id"),
            repo_url=getattr(recipe, "repo_url", None),
            expires_at=queued + timedelta(seconds=verify_request.preview_expires_in_seconds),
            metadata={
                "source": "repo_demo_recipe_candidate_verify",
                "execution_mode": "async",
                "public": verify_request.public,
                "base_image": verify_request.base_image,
                "preview_expires_in_seconds": verify_request.preview_expires_in_seconds,
                "create_timeout_seconds": verify_request.create_timeout_seconds,
            },
        )
        sandbox_verification_queued = _sandbox_verification_queued_metadata(
            recipe_candidate=recipe_candidate,
            sandbox_run_id=str(sandbox_run.id),
            queued_at=queued_at,
        )
        recipe_metadata["sandbox_verification"] = sandbox_verification_queued
        recipe_metadata["recipe_generation"] = {
            **dict(recipe_metadata.get("recipe_generation") or {}),
            "mode": "candidate_after_index",
            "status": "verification_running",
            "stage": "candidate_verification_queued",
            "candidate_id": recipe_candidate.get("id"),
            "sandbox_run_id": str(sandbox_run.id),
            "next_step": "poll_candidate_sandbox_verification_result",
            "updated_at": queued_at,
        }
        recipe.metadata_json = recipe_metadata
        recipe_response = await _prepare_recipe_response(session, recipe)
        await session.commit()
        _schedule_recipe_candidate_verification_run(
            recipe_id=recipe_id,
            organization_id=verify_request.organization_id,
            sandbox_run_id=str(sandbox_run.id),
            preview_expires_in_seconds=verify_request.preview_expires_in_seconds,
            public=verify_request.public,
            create_timeout_seconds=verify_request.create_timeout_seconds,
            base_image=verify_request.base_image,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        return HobbesRepoDemoRecipeCandidateVerifyResponse(
            recipe=recipe_response,
            recipe_candidate=recipe_candidate,
            sandbox_verification=sandbox_verification_queued,
            sandbox_run=_sandbox_run_to_response(sandbox_run),
            sandbox=None,
        )

    started = datetime.now(timezone.utc)
    started_at = started.isoformat()
    started_monotonic = time.monotonic()
    sandbox_run = await sandbox_run_repo.create_run(
        organization_id=verify_request.organization_id,
        recipe_id=recipe_id,
        created_by_user_id=getattr(current_user, "id", None) if current_user else None,
        run_type="verification",
        status="creating",
        candidate_id=recipe_candidate.get("id"),
        repo_index_id=recipe_candidate.get("repo_index_id"),
        repo_url=getattr(recipe, "repo_url", None),
        started_at=started,
        expires_at=started + timedelta(seconds=verify_request.preview_expires_in_seconds),
        metadata={
            "source": "repo_demo_recipe_candidate_verify",
            "public": verify_request.public,
            "base_image": verify_request.base_image,
            "preview_expires_in_seconds": verify_request.preview_expires_in_seconds,
            "create_timeout_seconds": verify_request.create_timeout_seconds,
        },
    )
    sandbox_verification_running = _sandbox_verification_running_metadata(
        recipe_candidate=recipe_candidate,
        started_at=started_at,
    )
    sandbox_verification_running["sandbox_run_id"] = str(sandbox_run.id)
    recipe_metadata["sandbox_verification"] = sandbox_verification_running
    recipe_metadata["recipe_generation"] = {
        **dict(recipe_metadata.get("recipe_generation") or {}),
        "mode": "candidate_after_index",
        "status": "verification_running",
        "stage": "candidate_verification",
        "candidate_id": recipe_candidate.get("id"),
        "sandbox_run_id": str(sandbox_run.id),
        "next_step": "wait_for_candidate_sandbox_verification_result",
        "updated_at": started_at,
    }
    recipe.metadata_json = recipe_metadata
    await session.commit()

    candidate_recipe = _candidate_recipe_view(recipe, recipe_candidate, candidate_payload)
    try:
        sandbox_response, plan = await _launch_recipe_sandbox(
            recipe=candidate_recipe,
            organization_id=verify_request.organization_id,
            preview_expires_in_seconds=verify_request.preview_expires_in_seconds,
            public=verify_request.public,
            create_timeout_seconds=verify_request.create_timeout_seconds,
            base_image=verify_request.base_image,
        )
    except (HobbesConfigError, DaytonaSandboxError, RuntimeError) as exc:
        completed = datetime.now(timezone.utc)
        completed_at = completed.isoformat()
        recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
        sandbox_verification_failed = _sandbox_verification_failed_metadata(
            recipe_candidate=recipe_candidate,
            started_at=started_at,
            completed_at=completed_at,
            elapsed_seconds=time.monotonic() - started_monotonic,
            error=str(exc),
        )
        sandbox_verification_failed["sandbox_run_id"] = str(sandbox_run.id)
        recipe_metadata["sandbox_verification"] = sandbox_verification_failed
        recipe_metadata["recipe_generation"] = {
            **dict(recipe_metadata.get("recipe_generation") or {}),
            "mode": "candidate_after_index",
            "status": "verification_failed",
            "stage": "candidate_verification_failed",
            "candidate_id": recipe_candidate.get("id"),
            "sandbox_run_id": str(sandbox_run.id),
            "next_step": "revise_recipe_candidate_with_sandbox_logs",
            "updated_at": completed_at,
        }
        recipe.metadata_json = recipe_metadata
        failure_bundle = _recipe_candidate_repair_bundle(
            recipe=recipe,
            recipe_metadata=recipe_metadata,
            recipe_candidate=recipe_candidate,
            candidate_payload=candidate_payload,
            sandbox_run=sandbox_run,
            error=str(exc),
            completed_at=completed_at,
        )
        await sandbox_run_repo.mark_failed(
            sandbox_run,
            completed_at=completed,
            error=str(exc),
            failure_bundle=failure_bundle,
        )
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    completed = datetime.now(timezone.utc)
    completed_at = completed.isoformat()
    recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
    sandbox_verification = _sandbox_verification_passed_metadata(
        recipe_candidate=recipe_candidate,
        sandbox_response=sandbox_response,
        plan=plan,
        started_at=started_at,
        completed_at=completed_at,
        elapsed_seconds=time.monotonic() - started_monotonic,
    )
    sandbox_verification["sandbox_run_id"] = str(sandbox_run.id)
    recipe_metadata["sandbox_verification"] = sandbox_verification
    recipe_metadata["recipe_generation"] = {
        **dict(recipe_metadata.get("recipe_generation") or {}),
        "mode": "candidate_after_index",
        "status": "candidate_verified_pending_promotion",
        "stage": "candidate_verified",
        "candidate_id": recipe_candidate.get("id"),
        "sandbox_run_id": str(sandbox_run.id),
        "next_step": "review_and_promote_verified_candidate",
        "updated_at": completed_at,
    }
    recipe.metadata_json = recipe_metadata
    await sandbox_run_repo.mark_passed(
        sandbox_run,
        completed_at=completed,
        sandbox_id=sandbox_response.sandbox_id,
        preview_url=sandbox_response.preview.url if sandbox_response.preview else None,
        preview_urls=_sandbox_preview_snapshots(sandbox_response),
        launch_plan=_sandbox_launch_plan_snapshot(plan),
        checks=[
            {
                "name": "candidate_sandbox_launch",
                "status": "passed",
                "sandbox_id": sandbox_response.sandbox_id,
                "preview_url": sandbox_response.preview.url if sandbox_response.preview else None,
                "completed_at": completed_at,
            }
        ],
        metadata={
            "stage": "candidate_verified",
            "elapsed_seconds": round(time.monotonic() - started_monotonic, 3),
        },
    )
    recipe_response = await _prepare_recipe_response(session, recipe)
    await session.commit()
    return HobbesRepoDemoRecipeCandidateVerifyResponse(
        recipe=recipe_response,
        recipe_candidate=recipe_candidate,
        sandbox_verification=sandbox_verification,
        sandbox_run=_sandbox_run_to_response(sandbox_run),
        sandbox=sandbox_response,
    )


@router.get(
    "/repo-demo/sandbox-runs/{run_id}",
    response_model=DaytonaSandboxRunResponse,
)
async def get_hobbes_repo_demo_sandbox_run(
    run_id: str,
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, organization_id)
    repo = DaytonaSandboxRunRepository(session)
    run = await repo.get_for_org(run_id=run_id, organization_id=organization_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sandbox run not found.",
        )
    return _sandbox_run_to_response(run)


@router.get(
    "/repo-demo/recipes/{recipe_id}/recipe-candidate/repair-bundle",
    response_model=HobbesRepoDemoRecipeCandidateRepairBundleResponse,
)
async def get_hobbes_repo_demo_recipe_candidate_repair_bundle(
    recipe_id: str,
    organization_id: str = Query(...),
    sandbox_run_id: str | None = Query(None),
    candidate_id: str | None = Query(None),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, organization_id)
    recipe_repo = DaytonaDemoRecipeRepository(session)
    sandbox_run_repo = DaytonaSandboxRunRepository(session)
    recipe = await recipe_repo.get_for_org(recipe_id=recipe_id, organization_id=organization_id)
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )

    recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
    recipe_candidate, candidate_payload = _recipe_candidate_payload(recipe_metadata)
    if candidate_id and recipe_candidate.get("id") != candidate_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Requested candidate_id does not match the current recipe candidate.",
        )

    sandbox_verification = recipe_metadata.get("sandbox_verification")
    if not isinstance(sandbox_verification, dict):
        sandbox_verification = {}
    resolved_run_id = sandbox_run_id or sandbox_verification.get("sandbox_run_id")
    if not resolved_run_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No sandbox verification run is available for repair.",
        )

    sandbox_run = await sandbox_run_repo.get_for_org(
        run_id=str(resolved_run_id),
        organization_id=organization_id,
    )
    if sandbox_run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sandbox run not found.",
        )
    if sandbox_run.recipe_id and str(sandbox_run.recipe_id) != str(getattr(recipe, "id", "")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Sandbox run does not belong to this recipe.",
        )
    if sandbox_run.candidate_id and sandbox_run.candidate_id != recipe_candidate.get("id"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Sandbox run does not match the current recipe candidate.",
        )
    if sandbox_run.status != "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Repair bundle is only available after failed candidate verification.",
        )

    existing_bundle = sandbox_run.failure_bundle_json
    repair_bundle = (
        existing_bundle
        if isinstance(existing_bundle, dict) and existing_bundle.get("schema_version") == 1
        else _recipe_candidate_repair_bundle(
            recipe=recipe,
            recipe_metadata=recipe_metadata,
            recipe_candidate=recipe_candidate,
            candidate_payload=candidate_payload,
            sandbox_run=sandbox_run,
        )
    )
    return HobbesRepoDemoRecipeCandidateRepairBundleResponse(
        recipe=_recipe_to_response(recipe),
        recipe_candidate=recipe_candidate,
        sandbox_run=_sandbox_run_to_response(sandbox_run),
        repair_bundle=repair_bundle,
    )


@router.post(
    "/repo-demo/recipes/{recipe_id}/recipe-candidate/repair",
    response_model=HobbesRepoDemoRecipeCandidateRepairResponse,
)
async def repair_hobbes_repo_demo_recipe_candidate(
    recipe_id: str,
    repair_request: HobbesRepoDemoRecipeCandidateRepairRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, repair_request.organization_id)
    recipe_repo = DaytonaDemoRecipeRepository(session)
    sandbox_run_repo = DaytonaSandboxRunRepository(session)
    recipe = await recipe_repo.get_for_org(
        recipe_id=recipe_id,
        organization_id=repair_request.organization_id,
    )
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )

    recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
    recipe_candidate, candidate_payload = _recipe_candidate_payload(recipe_metadata)
    if repair_request.candidate_id and recipe_candidate.get("id") != repair_request.candidate_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Requested candidate_id does not match the current recipe candidate.",
        )

    sandbox_verification = recipe_metadata.get("sandbox_verification")
    if not isinstance(sandbox_verification, dict):
        sandbox_verification = {}
    resolved_run_id = repair_request.sandbox_run_id or sandbox_verification.get("sandbox_run_id")
    if not resolved_run_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No sandbox verification run is available for repair.",
        )

    sandbox_run = await sandbox_run_repo.get_for_org(
        run_id=str(resolved_run_id),
        organization_id=repair_request.organization_id,
    )
    if sandbox_run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sandbox run not found.",
        )
    if sandbox_run.recipe_id and str(sandbox_run.recipe_id) != str(getattr(recipe, "id", "")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Sandbox run does not belong to this recipe.",
        )
    if sandbox_run.candidate_id and sandbox_run.candidate_id != recipe_candidate.get("id"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Sandbox run does not match the current recipe candidate.",
        )
    if sandbox_run.status != "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Candidate repair is only available after failed candidate verification.",
        )

    existing_bundle = sandbox_run.failure_bundle_json
    repair_bundle = (
        existing_bundle
        if isinstance(existing_bundle, dict) and existing_bundle.get("schema_version") == 1
        else _recipe_candidate_repair_bundle(
            recipe=recipe,
            recipe_metadata=recipe_metadata,
            recipe_candidate=recipe_candidate,
            candidate_payload=candidate_payload,
            sandbox_run=sandbox_run,
        )
    )

    repair_attempts = recipe_metadata.get("repair_attempts")
    if not isinstance(repair_attempts, list):
        repair_attempts = []
    max_attempts = int((repair_bundle.get("constraints") or {}).get("max_repair_attempts") or 3)
    if len(repair_attempts) >= max_attempts and not repair_request.force:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Maximum repair attempts reached for this recipe candidate.",
        )

    requested_at = datetime.now(timezone.utc).isoformat()
    try:
        agent_response = await CodebaseAgentClient().repair_recipe_candidate(
            repair_bundle=repair_bundle,
            metadata={
                **repair_request.metadata,
                "source": "hobbes_backend_repo_demo_candidate_repair",
                "organization_id": repair_request.organization_id,
                "recipe_id": recipe_id,
                "candidate_id": recipe_candidate.get("id"),
                "sandbox_run_id": str(sandbox_run.id),
                "requested_by_user_id": getattr(current_user, "id", None) if current_user else None,
            },
        )
    except CodebaseAgentClientNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except CodebaseAgentClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    agent_status = str(agent_response.get("status") or "").strip().lower()
    if agent_status not in {"repaired", "blocked", "no_change"}:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Codebase-agent repair returned an invalid status.",
        )

    completed_at = datetime.now(timezone.utc).isoformat()
    repair_attempt_id = str(uuid4())
    new_candidate: dict[str, Any] | None = None
    if agent_status == "repaired":
        repaired_payload = _validate_repaired_candidate_payload(
            agent_response.get("revised_candidate") or agent_response.get("candidate")
        )
        new_candidate = _build_candidate_metadata_from_repair(
            current_candidate=recipe_candidate,
            repaired_candidate_payload=repaired_payload,
            repair_attempt_id=repair_attempt_id,
            repaired_at=completed_at,
            agent_response=agent_response,
        )

    repair_attempt = {
        "id": repair_attempt_id,
        "status": agent_status,
        "requested_at": requested_at,
        "completed_at": completed_at,
        "candidate_id": recipe_candidate.get("id"),
        "new_candidate_id": new_candidate.get("id") if new_candidate else None,
        "sandbox_run_id": str(sandbox_run.id),
        "repo_index_id": recipe_candidate.get("repo_index_id"),
        "change_summary": agent_response.get("change_summary"),
        "commands_changed": agent_response.get("commands_changed") or [],
        "confidence": agent_response.get("confidence"),
        "blockers": agent_response.get("blockers") or [],
        "evidence": agent_response.get("evidence") or [],
        "model": agent_response.get("model"),
        "usage": agent_response.get("usage") or {},
        "metadata": repair_request.metadata,
    }
    repair_attempts.append(repair_attempt)
    recipe_metadata["repair_attempts"] = repair_attempts

    if new_candidate is not None:
        recipe_metadata["recipe_candidate"] = new_candidate
        recipe_metadata["sandbox_verification"] = _sandbox_verification_metadata_for_candidate(
            recipe=recipe,
            recipe_candidate=new_candidate,
            updated_at=completed_at,
        )
        recipe_metadata["recipe_generation"] = {
            **dict(recipe_metadata.get("recipe_generation") or {}),
            "mode": "candidate_after_index",
            "status": "candidate_repaired_ready_for_verification",
            "stage": "candidate_repaired",
            "candidate_id": new_candidate.get("id"),
            "previous_candidate_id": recipe_candidate.get("id"),
            "repair_attempt_id": repair_attempt_id,
            "sandbox_run_id": str(sandbox_run.id),
            "next_step": "review_repaired_candidate_then_verify_again",
            "updated_at": completed_at,
        }
        response_candidate = new_candidate
    else:
        recipe_metadata["recipe_generation"] = {
            **dict(recipe_metadata.get("recipe_generation") or {}),
            "mode": "candidate_after_index",
            "status": f"candidate_repair_{agent_status}",
            "stage": "candidate_repair_finished",
            "candidate_id": recipe_candidate.get("id"),
            "repair_attempt_id": repair_attempt_id,
            "sandbox_run_id": str(sandbox_run.id),
            "next_step": "review_repair_result",
            "updated_at": completed_at,
        }
        response_candidate = recipe_candidate

    recipe.metadata_json = recipe_metadata
    recipe_response = await _prepare_recipe_response(session, recipe)
    await session.commit()

    return HobbesRepoDemoRecipeCandidateRepairResponse(
        recipe=recipe_response,
        recipe_candidate=response_candidate,
        sandbox_run=_sandbox_run_to_response(sandbox_run),
        repair_bundle=repair_bundle,
        repair_attempt=repair_attempt,
        agent_response=agent_response,
    )


@router.post(
    "/repo-demo/recipes/{recipe_id}/recipe-candidate/repair-loop",
    response_model=HobbesRepoDemoRecipeCandidateRepairLoopResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_hobbes_repo_demo_recipe_candidate_repair_loop(
    recipe_id: str,
    loop_request: HobbesRepoDemoRecipeCandidateRepairLoopRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, loop_request.organization_id)
    recipe_repo = DaytonaDemoRecipeRepository(session)
    sandbox_run_repo = DaytonaSandboxRunRepository(session)
    recipe = await recipe_repo.get_for_org(
        recipe_id=recipe_id,
        organization_id=loop_request.organization_id,
    )
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )

    recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
    recipe_candidate, _candidate_payload = _recipe_candidate_payload(recipe_metadata)
    if loop_request.candidate_id and recipe_candidate.get("id") != loop_request.candidate_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Requested candidate_id does not match the current recipe candidate.",
        )

    existing_loop = recipe_metadata.get("repair_loop")
    if (
        isinstance(existing_loop, dict)
        and existing_loop.get("current_candidate_id") == recipe_candidate.get("id")
        and str(existing_loop.get("status") or "").lower() in ACTIVE_REPAIR_LOOP_STATUSES
        and not loop_request.force
    ):
        sandbox_run = None
        sandbox_run_id = existing_loop.get("last_sandbox_run_id")
        if sandbox_run_id:
            sandbox_run = await sandbox_run_repo.get_for_org(
                run_id=str(sandbox_run_id),
                organization_id=loop_request.organization_id,
            )
        return HobbesRepoDemoRecipeCandidateRepairLoopResponse(
            recipe=_recipe_to_response(recipe),
            recipe_candidate=recipe_candidate,
            repair_loop=existing_loop,
            sandbox_run=_sandbox_run_to_response(sandbox_run) if sandbox_run is not None else None,
        )

    now = datetime.now(timezone.utc).isoformat()
    repair_attempts = recipe_metadata.get("repair_attempts")
    if not isinstance(repair_attempts, list):
        repair_attempts = []
    sandbox_verification = recipe_metadata.get("sandbox_verification")
    if not isinstance(sandbox_verification, dict):
        sandbox_verification = {}
    repair_loop_id = str(uuid4())
    repair_loop = {
        "id": repair_loop_id,
        "status": "queued",
        "stage": "repair_loop_queued",
        "recipe_id": recipe_id,
        "organization_id": loop_request.organization_id,
        "current_candidate_id": recipe_candidate.get("id"),
        "max_attempts": loop_request.max_attempts,
        "repair_attempt_count": 0,
        "verification_attempt_count": 0,
        "initial_repair_attempt_count": len(repair_attempts),
        "last_sandbox_run_id": sandbox_verification.get("sandbox_run_id"),
        "requested_by_user_id": getattr(current_user, "id", None) if current_user else None,
        "requested_at": now,
        "updated_at": now,
        "next_step": "verify_candidate_in_sandbox",
        "options": {
            "preview_expires_in_seconds": loop_request.preview_expires_in_seconds,
            "public": loop_request.public,
            "create_timeout_seconds": loop_request.create_timeout_seconds,
            "base_image": loop_request.base_image,
        },
        "metadata": loop_request.metadata,
    }
    recipe_metadata["repair_loop"] = repair_loop
    recipe_metadata["recipe_generation"] = {
        **dict(recipe_metadata.get("recipe_generation") or {}),
        "mode": "candidate_after_index",
        "status": "repair_loop_queued",
        "stage": "repair_loop_queued",
        "candidate_id": recipe_candidate.get("id"),
        "repair_loop_id": repair_loop_id,
        "next_step": "wait_for_repair_loop_result",
        "updated_at": now,
    }
    recipe.metadata_json = recipe_metadata
    recipe_response = await _prepare_recipe_response(session, recipe)
    await session.commit()

    _schedule_recipe_candidate_repair_loop(
        recipe_id=recipe_id,
        organization_id=loop_request.organization_id,
        repair_loop_id=repair_loop_id,
        max_attempts=loop_request.max_attempts,
        preview_expires_in_seconds=loop_request.preview_expires_in_seconds,
        public=loop_request.public,
        create_timeout_seconds=loop_request.create_timeout_seconds,
        base_image=loop_request.base_image,
        metadata=loop_request.metadata,
        requested_by_user_id=getattr(current_user, "id", None) if current_user else None,
    )

    return HobbesRepoDemoRecipeCandidateRepairLoopResponse(
        recipe=recipe_response,
        recipe_candidate=recipe_candidate,
        repair_loop=repair_loop,
        sandbox_run=None,
    )


@router.post(
    "/repo-demo/recipes/{recipe_id}/recipe-candidate/review",
    response_model=HobbesRepoDemoRecipeCandidateReviewResponse,
)
async def review_hobbes_repo_demo_recipe_candidate(
    recipe_id: str,
    review_request: HobbesRepoDemoRecipeCandidateReviewRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, review_request.organization_id)
    repo = DaytonaDemoRecipeRepository(session)
    recipe = await repo.get_for_org(
        recipe_id=recipe_id,
        organization_id=review_request.organization_id,
    )
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )

    recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
    recipe_candidate, _candidate_payload = _recipe_candidate_payload(recipe_metadata)
    if review_request.candidate_id and recipe_candidate.get("id") != review_request.candidate_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Requested candidate_id does not match the current recipe candidate.",
        )

    reviewed_at = datetime.now(timezone.utc).isoformat()
    sandbox_verification = recipe_metadata.get("sandbox_verification")
    if not isinstance(sandbox_verification, dict):
        sandbox_verification = {}
    repair = recipe_candidate.get("repair")
    if not isinstance(repair, dict):
        repair = {}

    review_entry = {
        "id": str(uuid4()),
        "candidate_id": recipe_candidate.get("id"),
        "decision": review_request.decision,
        "notes": review_request.notes,
        "reviewed_at": reviewed_at,
        "reviewed_by_user_id": getattr(current_user, "id", None) if current_user else None,
        "recipe_id": recipe_id,
        "repo_index_id": recipe_candidate.get("repo_index_id"),
        "candidate_source": recipe_candidate.get("source"),
        "repair_attempt_id": repair.get("attempt_id"),
        "sandbox_run_id": sandbox_verification.get("sandbox_run_id"),
        "metadata": review_request.metadata,
    }

    candidate_reviews = _candidate_reviews_for_metadata(recipe_metadata)
    candidate_reviews.append(review_entry)
    recipe_metadata["candidate_reviews"] = candidate_reviews
    recipe_metadata["candidate_review"] = _repo_demo_candidate_review_state(recipe_metadata)

    next_step_by_decision = {
        "approved": "verify_repaired_candidate" if repair else "verify_candidate",
        "rejected": "review_repair_result",
        "needs_changes": "review_repair_result",
    }
    recipe_metadata["recipe_generation"] = {
        **dict(recipe_metadata.get("recipe_generation") or {}),
        "review_status": review_request.decision,
        "review_id": review_entry["id"],
        "reviewed_at": reviewed_at,
        "next_step": next_step_by_decision[review_request.decision],
        "updated_at": reviewed_at,
    }

    recipe.metadata_json = recipe_metadata
    recipe_response = await _prepare_recipe_response(session, recipe)
    await session.commit()
    response_review = recipe_response.metadata.get("candidate_review")
    return HobbesRepoDemoRecipeCandidateReviewResponse(
        recipe=recipe_response,
        recipe_candidate=recipe_candidate,
        review_entry=review_entry,
        candidate_review=response_review if isinstance(response_review, dict) else {},
    )


@router.post(
    "/repo-demo/recipes/{recipe_id}/recipe-candidate/promote",
    response_model=HobbesRepoDemoRecipeCandidatePromoteResponse,
)
async def promote_hobbes_repo_demo_recipe_candidate(
    recipe_id: str,
    promote_request: HobbesRepoDemoRecipeCandidatePromoteRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, promote_request.organization_id)
    repo = DaytonaDemoRecipeRepository(session)
    recipe = await repo.get_for_org(
        recipe_id=recipe_id,
        organization_id=promote_request.organization_id,
    )
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )

    recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
    recipe_candidate, candidate_payload = _recipe_candidate_payload(recipe_metadata)
    if promote_request.candidate_id and recipe_candidate.get("id") != promote_request.candidate_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Requested candidate_id does not match the current recipe candidate.",
        )

    sandbox_verification = recipe_metadata.get("sandbox_verification")
    if not isinstance(sandbox_verification, dict) or sandbox_verification.get("status") != "passed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Recipe candidate must pass sandbox verification before promotion.",
        )
    if sandbox_verification.get("candidate_id") != recipe_candidate.get("id"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Sandbox verification does not match the current recipe candidate.",
        )

    config = candidate_payload.get("config")
    if not isinstance(config, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Recipe candidate config is missing.",
        )

    now = datetime.now(timezone.utc)
    promoted_at = now.isoformat()
    recipe.package_manager = str(candidate_payload.get("package_manager") or recipe.package_manager)
    recipe.config_json = config
    recipe.env_template_json = _candidate_string_dict(candidate_payload.get("env_template"))
    recipe.demo_json = candidate_payload.get("demo") if isinstance(candidate_payload.get("demo"), dict) else {}
    recipe.status = "verified"
    recipe.last_verified_at = now
    recipe.verified_commit_sha = recipe_candidate.get("commit_sha")
    recipe.verified_branch = recipe_candidate.get("branch") or recipe.branch
    sandbox = sandbox_verification.get("sandbox") if isinstance(sandbox_verification.get("sandbox"), dict) else {}
    recipe.last_sandbox_id = sandbox.get("sandbox_id")
    recipe.last_preview_url = _preview_url_from_sandbox_verification(sandbox_verification)
    recipe.last_launch_metadata_json = {
        "source": "recipe_candidate_promotion",
        "candidate_id": recipe_candidate.get("id"),
        "repo_index_id": recipe_candidate.get("repo_index_id"),
        "sandbox_verification": sandbox_verification,
    }
    recipe.last_error = None

    recipe_metadata["recipe_generation"] = {
        **dict(recipe_metadata.get("recipe_generation") or {}),
        "mode": "candidate_after_index",
        "status": "verified",
        "stage": "candidate_promoted",
        "candidate_id": recipe_candidate.get("id"),
        "promoted_at": promoted_at,
        "updated_at": promoted_at,
        "next_step": "recipe_ready_for_launch",
    }
    recipe_metadata["sandbox_verification"] = {
        **sandbox_verification,
        "promoted_at": promoted_at,
        "updated_at": promoted_at,
    }
    recipe.metadata_json = recipe_metadata
    recipe_response = await _prepare_recipe_response(session, recipe)
    await session.commit()
    return HobbesRepoDemoRecipeCandidatePromoteResponse(
        recipe=recipe_response,
        recipe_candidate=recipe_candidate,
        sandbox_verification=recipe_metadata["sandbox_verification"],
    )


@router.get("/repo-demo/github/status", response_model=HobbesGitHubAppStatusResponse)
async def get_hobbes_repo_demo_github_status(
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    _ensure_org_access(current_user, organization_id)
    install: dict[str, str | None] = {"url": None, "state": None}
    if github_app_service.has_install_url():
        try:
            install = github_app_service.build_install_url(organization_id=organization_id)
        except GitHubAppError:
            install = {"url": None, "state": None}
    return HobbesGitHubAppStatusResponse(
        configured=github_app_service.is_configured(),
        app_slug=github_app_service.app_slug or None,
        install_url_configured=github_app_service.has_install_url(),
        install_url=install["url"],
        state=install["state"],
    )


@router.get(
    "/repo-demo/github/install-url",
    response_model=HobbesGitHubInstallUrlResponse,
)
async def get_hobbes_repo_demo_github_install_url(
    organization_id: str = Query(...),
    redirect_path: str | None = Query(None),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    _ensure_org_access(current_user, organization_id)
    try:
        install = github_app_service.build_install_url(
            organization_id=organization_id,
            redirect_path=redirect_path,
        )
    except GitHubAppError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return HobbesGitHubInstallUrlResponse(url=str(install["url"]), state=install["state"])


@router.put(
    "/repo-demo/github/installations",
    response_model=HobbesGitHubInstallationResponse,
)
async def upsert_hobbes_repo_demo_github_installation(
    upsert_request: HobbesGitHubInstallationUpsertRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, upsert_request.organization_id)
    repo = DaytonaGithubInstallationRepository(session)
    installation = await repo.create_or_update(
        organization_id=upsert_request.organization_id,
        created_by_user_id=getattr(current_user, "id", None) if current_user else None,
        installation_id=upsert_request.installation_id,
        account_login=upsert_request.account_login,
        account_type=upsert_request.account_type,
        account_id=upsert_request.account_id,
        repository_selection=upsert_request.repository_selection,
        permissions=upsert_request.permissions,
        metadata=upsert_request.metadata,
    )
    await session.commit()
    return _github_installation_to_response(installation)


@router.post(
    "/repo-demo/github/installations/sync",
    response_model=HobbesGitHubInstallationResponse,
)
async def sync_hobbes_repo_demo_github_installation(
    sync_request: HobbesGitHubInstallationSyncRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, sync_request.organization_id)
    try:
        state_payload = github_app_service.verify_install_state(sync_request.state)
    except GitHubAppError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    if state_payload and str(state_payload.get("organization_id")) != str(sync_request.organization_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="GitHub installation state does not match this organization.",
        )

    try:
        installation_metadata = await github_app_service.get_installation(sync_request.installation_id)
    except GitHubAppError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    repo = DaytonaGithubInstallationRepository(session)
    metadata = {
        **installation_metadata.get("metadata", {}),
        "setup_action": sync_request.setup_action,
        "state_verified": bool(state_payload),
    }
    installation = await repo.create_or_update(
        organization_id=sync_request.organization_id,
        created_by_user_id=getattr(current_user, "id", None) if current_user else None,
        installation_id=installation_metadata.get("installation_id") or sync_request.installation_id,
        account_login=installation_metadata.get("account_login"),
        account_type=installation_metadata.get("account_type"),
        account_id=installation_metadata.get("account_id"),
        repository_selection=installation_metadata.get("repository_selection"),
        permissions=installation_metadata.get("permissions") or {},
        metadata=metadata,
    )
    await session.commit()
    return _github_installation_to_response(installation)


@router.get(
    "/repo-demo/github/installations",
    response_model=list[HobbesGitHubInstallationResponse],
)
async def list_hobbes_repo_demo_github_installations(
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, organization_id)
    repo = DaytonaGithubInstallationRepository(session)
    installations = await repo.list_for_org(organization_id)
    return [_github_installation_to_response(installation) for installation in installations]


@router.get(
    "/repo-demo/github/installations/{installation_id}/repositories",
    response_model=HobbesGitHubRepositoriesResponse,
)
async def list_hobbes_repo_demo_github_repositories(
    installation_id: str,
    organization_id: str = Query(...),
    page: int = Query(1, ge=1),
    per_page: int = Query(100, ge=1, le=100),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, organization_id)
    installation_repo = DaytonaGithubInstallationRepository(session)
    installation = await installation_repo.get_for_org(
        organization_id=organization_id,
        installation_id=installation_id,
    )
    if installation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="GitHub installation not found for this organization.",
        )
    try:
        result = await github_app_service.list_installation_repositories(
            installation_id,
            page=page,
            per_page=per_page,
        )
    except GitHubAppError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    return HobbesGitHubRepositoriesResponse(
        installation_id=installation_id,
        total_count=result["total_count"],
        repositories=result["repositories"],
    )


@router.post(
    "/repo-demo/github/recipes/draft",
    response_model=HobbesGitHubDraftRecipeResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_hobbes_repo_demo_github_draft_recipe(
    draft_request: HobbesGitHubDraftRecipeRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, draft_request.organization_id)
    installation_repo = DaytonaGithubInstallationRepository(session)
    installation = await installation_repo.get_for_org(
        organization_id=draft_request.organization_id,
        installation_id=draft_request.installation_id,
    )
    if installation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="GitHub installation not found for this organization.",
        )

    branch = draft_request.branch or draft_request.default_branch
    try:
        files = await github_app_service.fetch_repository_setup_files(
            installation_id=draft_request.installation_id,
            repo_full_name=draft_request.repo_full_name,
            ref=branch,
        )
        analysis = load_or_infer_hobbes_config_from_files(
            files,
            root_dir=draft_request.root_dir,
        )
    except (GitHubAppError, HobbesConfigError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    repo_url = draft_request.repo_url or f"https://github.com/{draft_request.repo_full_name}.git"
    recipe_repo = DaytonaDemoRecipeRepository(session)
    recipe = await recipe_repo.create_recipe(
        organization_id=draft_request.organization_id,
        created_by_user_id=getattr(current_user, "id", None) if current_user else None,
        name=draft_request.name or draft_request.repo_full_name,
        repo_provider="github",
        repo_url=repo_url,
        repo_full_name=draft_request.repo_full_name,
        github_installation_id=draft_request.installation_id,
        github_repository_id=draft_request.github_repository_id,
        branch=branch,
        root_dir=draft_request.root_dir,
        package_manager=str(analysis.get("detected", {}).get("package_manager") or "npm"),
        config=analysis["config"],
        env_template={},
        demo=draft_request.demo,
        metadata={
            **draft_request.metadata,
            "analysis_source": analysis["source"],
            "analysis_warnings": analysis["warnings"],
            "analysis_detected": analysis["detected"],
        },
    )
    trigger = "repo_demo_recipe_draft"
    now = datetime.now(timezone.utc).isoformat()
    recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
    recipe_metadata["recipe_generation"] = {
        "mode": "candidate_after_index",
        "status": "indexing",
        "stage": "indexing",
        "candidate_status": "not_started",
        "provisional_config_source": analysis["source"],
        "provisional_config_kind": "package_metadata_heuristic",
        "next_step": "wait_for_completed_index_then_generate_recipe_candidate",
        "updated_at": now,
    }
    recipe.metadata_json = recipe_metadata

    indexing_job: dict[str, Any] | None = None
    try:
        indexing_job = await _submit_recipe_indexing_job(
            recipe=recipe,
            organization_id=draft_request.organization_id,
            recipe_id=str(recipe.id),
            requested_by=_recipe_requested_by(current_user),
            trigger=trigger,
            target_ref=branch,
            metadata={
                **draft_request.metadata,
                "analysis_source": analysis["source"],
                "analysis_warnings": analysis["warnings"],
                "candidate_mode": "candidate_after_index",
            },
        )
    except CodeIndexingClientNotConfigured as exc:
        recipe_metadata["code_indexing"] = {
            "status": "not_submitted",
            "trigger": trigger,
            "submitted_at": now,
            "error_code": "not_configured",
            "error_message": str(exc),
        }
        recipe_metadata["recipe_generation"] = _recipe_generation_metadata_for_index_status(
            current=recipe_metadata["recipe_generation"],
            code_indexing=recipe_metadata["code_indexing"],
            updated_at=now,
        )
    except CodeIndexingClientError as exc:
        recipe_metadata["code_indexing"] = {
            "status": "submit_failed",
            "trigger": trigger,
            "submitted_at": now,
            "error_code": "submit_failed",
            "error_message": str(exc),
        }
        recipe_metadata["recipe_generation"] = {
            **recipe_metadata["recipe_generation"],
            "status": "index_submission_failed",
            "stage": "index_submission_failed",
            "next_step": "retry_index_submission_before_recipe_generation",
            "updated_at": now,
        }
    else:
        recipe_metadata["code_indexing"] = _code_indexing_metadata_from_job(
            indexing_job,
            trigger=trigger,
            submitted_at=now,
        )
        recipe_metadata["recipe_generation"] = _recipe_generation_metadata_for_index_status(
            current=recipe_metadata["recipe_generation"],
            code_indexing=recipe_metadata["code_indexing"],
            updated_at=now,
        )

    recipe.metadata_json = recipe_metadata
    await session.commit()
    refresh = getattr(session, "refresh", None)
    if refresh is not None:
        await refresh(recipe)
    return HobbesGitHubDraftRecipeResponse(
        recipe=_recipe_to_response(recipe),
        analysis=HobbesRepoAnalyzeResponse(**analysis),
        indexing_job=indexing_job,
    )


@router.post(
    "/repo-demo/recipes/{recipe_id}/verify",
    response_model=HobbesRepoDemoRecipeVerifyResponse,
)
async def verify_hobbes_repo_demo_recipe(
    recipe_id: str,
    verify_request: HobbesRepoDemoRecipeVerifyRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, verify_request.organization_id)
    repo = DaytonaDemoRecipeRepository(session)
    recipe = await repo.get_for_org(
        recipe_id=recipe_id,
        organization_id=verify_request.organization_id,
    )
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )

    recipe = await repo.mark_verifying(recipe)
    await session.commit()
    verify_started_at = time.monotonic()

    try:
        sandbox_response, plan = await _launch_recipe_sandbox(
            recipe=recipe,
            organization_id=verify_request.organization_id,
            preview_expires_in_seconds=verify_request.preview_expires_in_seconds,
            public=verify_request.public,
            create_timeout_seconds=verify_request.create_timeout_seconds,
            base_image=verify_request.base_image,
        )
    except (HobbesConfigError, DaytonaSandboxError, RuntimeError) as exc:
        await repo.mark_failed(recipe, error=str(exc))
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    launch_metadata = {
        "sandbox": sandbox_response.model_dump(mode="json"),
        "setup_agent": sandbox_response.metadata.get("setup_agent"),
        "services": sandbox_response.metadata.get("services"),
        "service_timing": sandbox_response.metadata.get("timing"),
        "timing": {
            "total_verify_seconds": round(time.monotonic() - verify_started_at, 3),
        },
    }
    recipe = await repo.mark_verified(
        recipe,
        sandbox_id=sandbox_response.sandbox_id,
        preview_url=sandbox_response.preview.url if sandbox_response.preview else None,
        launch_metadata=launch_metadata,
    )
    await session.commit()
    return HobbesRepoDemoRecipeVerifyResponse(
        recipe=_recipe_to_response(recipe),
        sandbox=sandbox_response,
    )


@router.post(
    "/repo-demo/recipes/{recipe_id}/launch",
    response_model=HobbesRepoDemoRecipeLaunchResponse,
    status_code=status.HTTP_201_CREATED,
)
async def launch_hobbes_repo_demo_recipe(
    recipe_id: str,
    launch_request: HobbesRepoDemoRecipeLaunchRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_org_access(current_user, launch_request.organization_id)
    repo = DaytonaDemoRecipeRepository(session)
    recipe = await repo.get_for_org(
        recipe_id=recipe_id,
        organization_id=launch_request.organization_id,
    )
    if recipe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo recipe not found.",
        )
    if launch_request.require_verified and recipe.status != "verified":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Demo recipe must be verified before prospect launch.",
        )

    try:
        sandbox_response, _plan = await _launch_recipe_sandbox(
            recipe=recipe,
            organization_id=launch_request.organization_id,
            preview_expires_in_seconds=launch_request.preview_expires_in_seconds,
            public=launch_request.public,
            create_timeout_seconds=launch_request.create_timeout_seconds,
            base_image=launch_request.base_image,
        )
    except (HobbesConfigError, DaytonaSandboxError, RuntimeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    return HobbesRepoDemoRecipeLaunchResponse(
        recipe=_recipe_to_response(recipe),
        sandbox=sandbox_response,
    )
