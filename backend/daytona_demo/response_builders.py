"""Response and status builders for Daytona demo routes."""

from __future__ import annotations

from typing import Any

from .repo_demo_workflow import (
    repo_demo_candidate_review_state,
    repo_demo_workflow_state,
)
from .schemas import (
    CustomerDemoRecipeDraftMutationResponse,
    CustomerDemoRecipeDraftResponse,
    CustomerDemoRecipeVersionResponse,
    DaytonaRecipePhaseStatus,
    DaytonaSandboxPreviewResponse,
    DaytonaSandboxResponse,
    DaytonaSandboxRunResponse,
    HobbesGitHubInstallationResponse,
    HobbesRepoDemoRecipeResponse,
)


def sandbox_to_response(
    sandbox: Any,
    *,
    preview: DaytonaSandboxPreviewResponse | None = None,
    previews: list[DaytonaSandboxPreviewResponse] | None = None,
) -> DaytonaSandboxResponse:
    return DaytonaSandboxResponse(
        sandbox_id=sandbox.sandbox_id,
        name=sandbox.name,
        state=sandbox.state,
        organization_id=sandbox.organization_id,
        labels=sandbox.labels,
        metadata=sandbox.metadata,
        preview=preview,
        previews=previews or ([] if preview is None else [preview]),
    )


def recipe_to_response(recipe: Any) -> HobbesRepoDemoRecipeResponse:
    payload = recipe.to_dict()
    metadata = dict(payload.get("metadata") or {})
    candidate_review = repo_demo_candidate_review_state(metadata)
    response_metadata = {
        **metadata,
        "candidate_review": candidate_review,
    }
    payload["metadata"] = {
        **response_metadata,
        "workflow_state": repo_demo_workflow_state(
            recipe_status=payload.get("status"),
            metadata=response_metadata,
        ),
    }
    return HobbesRepoDemoRecipeResponse(**payload)


async def prepare_recipe_response(session: Any, recipe: Any) -> HobbesRepoDemoRecipeResponse:
    flush = getattr(session, "flush", None)
    if callable(flush):
        await flush()
    refresh = getattr(session, "refresh", None)
    if callable(refresh):
        await refresh(recipe)
    return recipe_to_response(recipe)


def customer_recipe_draft_to_response(recipe: Any) -> CustomerDemoRecipeDraftResponse:
    return CustomerDemoRecipeDraftResponse(**recipe.to_dict())


def customer_recipe_version_to_response(recipe_version: Any) -> CustomerDemoRecipeVersionResponse:
    return CustomerDemoRecipeVersionResponse(**recipe_version.to_dict())


def customer_recipe_mutation_to_response(result: Any) -> CustomerDemoRecipeDraftMutationResponse:
    return CustomerDemoRecipeDraftMutationResponse(
        draft=customer_recipe_draft_to_response(result.record),
        version=(
            customer_recipe_version_to_response(result.version)
            if result.version is not None
            else None
        ),
    )


def github_installation_to_response(installation: Any) -> HobbesGitHubInstallationResponse:
    return HobbesGitHubInstallationResponse(**installation.to_dict())


def recipe_launch_config(recipe: Any) -> dict[str, Any]:
    config = dict(recipe.config_json or {})
    env = dict(config.get("env") or {})
    env.update(recipe.env_template_json or {})
    if env:
        config["env"] = env
    if recipe.demo_json:
        config["demo"] = recipe.demo_json
    return config


def recipe_phase_statuses_from_metadata(metadata: dict[str, Any]) -> list[DaytonaRecipePhaseStatus]:
    timing = metadata.get("timing") or {}
    setup_steps = {
        str(step.get("name")): step.get("seconds")
        for step in [
            *(timing.get("setup_steps") or []),
            *(timing.get("snapshot_setup_steps") or []),
        ]
        if step.get("name")
    }
    setup_step_statuses = {
        str(step.get("name")): str(step.get("status") or "completed")
        for step in [
            *(timing.get("setup_steps") or []),
            *(timing.get("snapshot_setup_steps") or []),
        ]
        if step.get("name")
    }
    service_readiness = {
        str(step.get("name")): step.get("seconds")
        for step in timing.get("service_readiness") or []
        if step.get("name")
    }
    launch_mode = str(metadata.get("launch_mode") or timing.get("launch_mode") or "cold")
    setup_skipped = bool(metadata.get("setup_skipped"))
    preparation_status = "skipped" if launch_mode == "snapshot" and setup_skipped else "completed"
    return [
        DaytonaRecipePhaseStatus(
            name="clone",
            status=preparation_status,
            seconds=timing.get("clone_seconds"),
        ),
        DaytonaRecipePhaseStatus(
            name="postgres",
            status="ready",
            seconds=setup_steps.get("provision postgres") or setup_steps.get("start postgres"),
        ),
        DaytonaRecipePhaseStatus(
            name="migrate",
            status=setup_step_statuses.get("migrate database")
            or setup_step_statuses.get("database migrate")
            or preparation_status,
            seconds=setup_steps.get("migrate database") or setup_steps.get("database migrate"),
        ),
        DaytonaRecipePhaseStatus(
            name="seed",
            status=setup_step_statuses.get("seed demo data")
            or setup_step_statuses.get("database seed")
            or preparation_status,
            seconds=setup_steps.get("seed demo data") or setup_steps.get("database seed"),
        ),
        DaytonaRecipePhaseStatus(
            name="backend",
            status="ready",
            seconds=service_readiness.get("backend"),
            logs=service_log_path(metadata, "backend"),
        ),
        DaytonaRecipePhaseStatus(
            name="frontend",
            status="ready",
            seconds=service_readiness.get("frontend"),
            logs=service_log_path(metadata, "frontend"),
        ),
    ]


def recipe_prepare_phase_statuses_from_metadata(
    metadata: dict[str, Any],
) -> list[DaytonaRecipePhaseStatus]:
    timing = metadata.get("timing") or {}
    setup_steps = {
        str(step.get("name")): step.get("seconds")
        for step in timing.get("setup_steps") or []
        if step.get("name")
    }
    return [
        DaytonaRecipePhaseStatus(
            name="clone",
            status="completed",
            seconds=timing.get("clone_seconds"),
        ),
        DaytonaRecipePhaseStatus(
            name="postgres",
            status="ready",
            seconds=setup_steps.get("provision postgres"),
        ),
        DaytonaRecipePhaseStatus(
            name="migrate",
            status="completed",
            seconds=setup_steps.get("migrate database") or setup_steps.get("database migrate"),
        ),
        DaytonaRecipePhaseStatus(
            name="seed",
            status="completed",
            seconds=setup_steps.get("seed demo data") or setup_steps.get("database seed"),
        ),
        DaytonaRecipePhaseStatus(
            name="snapshot",
            status="completed",
            seconds=timing.get("snapshot_create_seconds"),
        ),
    ]


def service_log_path(metadata: dict[str, Any], service_name: str) -> str | None:
    for service in metadata.get("services") or []:
        if service.get("name") == service_name:
            return service.get("log_path")
    return None


def sandbox_preview_snapshots(sandbox_response: DaytonaSandboxResponse) -> list[dict[str, Any]]:
    if sandbox_response.previews:
        return [preview.model_dump(mode="json") for preview in sandbox_response.previews]
    if sandbox_response.preview:
        return [sandbox_response.preview.model_dump(mode="json")]
    return []


def sandbox_run_to_response(run: Any) -> DaytonaSandboxRunResponse:
    return DaytonaSandboxRunResponse(**run.to_dict())
