"""Backend-owned verify/repair loop for repo-demo recipe candidates."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, MutableSet
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from db.repositories.daytona_demo_recipe_repository import DaytonaDemoRecipeRepository
from db.repositories.daytona_sandbox_run_repository import DaytonaSandboxRunRepository

from .codebase_agent_client import (
    CodebaseAgentClient,
    CodebaseAgentClientError,
    CodebaseAgentClientNotConfigured,
)
from .repo_demo import HobbesConfigError
from .repo_demo_recipe_metadata import (
    build_candidate_metadata_from_repair,
    candidate_recipe_view,
    recipe_candidate_payload,
    recipe_candidate_repair_bundle,
    sandbox_launch_plan_snapshot,
    sandbox_verification_failed_metadata,
    sandbox_verification_metadata_for_candidate,
    sandbox_verification_passed_metadata,
    sandbox_verification_running_metadata,
    validate_repaired_candidate_payload,
)
from .repo_demo_sandbox_verification import new_repo_demo_session
from .response_builders import sandbox_preview_snapshots
from .schemas import DaytonaSandboxResponse
from .service import DaytonaPreview, DaytonaSandboxError, DaytonaSandboxLaunchError, DaytonaSandboxSummary

LaunchRecipeSandbox = Callable[..., Awaitable[tuple[DaytonaSandboxResponse, dict[str, Any]]]]
CodebaseAgentClientFactory = Callable[[], CodebaseAgentClient]

ACTIVE_REPAIR_LOOP_STATUSES = {"queued", "running", "verifying", "repairing"}


def schedule_recipe_candidate_repair_loop(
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
    launch_recipe_sandbox: LaunchRecipeSandbox,
    codebase_agent_client_factory: CodebaseAgentClientFactory,
    background_tasks: MutableSet[asyncio.Task],
    logger: logging.Logger,
) -> None:
    task = asyncio.create_task(
        execute_recipe_candidate_repair_loop(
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
            launch_recipe_sandbox=launch_recipe_sandbox,
            codebase_agent_client_factory=codebase_agent_client_factory,
            logger=logger,
        )
    )

    def _log_task_error(done: asyncio.Task) -> None:
        try:
            done.result()
        except asyncio.CancelledError:
            logger.warning("Repo demo repair loop task was cancelled: %s", repair_loop_id)
        except Exception:
            logger.exception("Repo demo repair loop task failed unexpectedly: %s", repair_loop_id)

    task.add_done_callback(_log_task_error)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)


async def execute_recipe_candidate_repair_loop(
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
    launch_recipe_sandbox: LaunchRecipeSandbox,
    codebase_agent_client_factory: CodebaseAgentClientFactory,
    logger: logging.Logger,
) -> None:
    session = await new_repo_demo_session()
    repair_count = 0
    verification_count = 0

    try:
        while True:
            recipe_repo = DaytonaDemoRecipeRepository(session)
            sandbox_run_repo = DaytonaSandboxRunRepository(session)
            recipe = await recipe_repo.get_for_org(
                recipe_id=recipe_id,
                organization_id=organization_id,
            )
            if recipe is None:
                logger.warning("Stopping repo demo repair loop because recipe disappeared: %s", repair_loop_id)
                return

            recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
            recipe_candidate, candidate_payload = recipe_candidate_payload(recipe_metadata)
            verification_count += 1
            started = datetime.now(timezone.utc)
            started_at = started.isoformat()
            started_monotonic = time.monotonic()

            repair_loop = _repair_loop_metadata(recipe_metadata, repair_loop_id=repair_loop_id)
            repair_loop.update(
                {
                    "status": "verifying",
                    "stage": "candidate_verification",
                    "current_candidate_id": recipe_candidate.get("id"),
                    "verification_attempt_count": verification_count,
                    "repair_attempt_count": repair_count,
                    "updated_at": started_at,
                }
            )
            recipe_metadata["repair_loop"] = repair_loop
            recipe_metadata["sandbox_verification"] = sandbox_verification_running_metadata(
                recipe_candidate=recipe_candidate,
                started_at=started_at,
            )
            recipe_metadata["recipe_generation"] = {
                **dict(recipe_metadata.get("recipe_generation") or {}),
                "mode": "candidate_after_index",
                "status": "verification_running",
                "stage": "repair_loop_candidate_verification",
                "candidate_id": recipe_candidate.get("id"),
                "repair_loop_id": repair_loop_id,
                "next_step": "wait_for_repair_loop_verification_result",
                "updated_at": started_at,
            }
            recipe.metadata_json = recipe_metadata
            sandbox_run = await sandbox_run_repo.create_run(
                organization_id=organization_id,
                recipe_id=recipe_id,
                created_by_user_id=requested_by_user_id,
                run_type="verification",
                status="creating",
                candidate_id=recipe_candidate.get("id"),
                repo_index_id=recipe_candidate.get("repo_index_id"),
                repo_url=getattr(recipe, "repo_url", None),
                started_at=started,
                expires_at=started + timedelta(seconds=preview_expires_in_seconds),
                metadata={
                    "source": "repo_demo_recipe_candidate_repair_loop",
                    "repair_loop_id": repair_loop_id,
                    "loop_verification_attempt": verification_count,
                    "loop_repair_attempt": repair_count,
                    "public": public,
                    "base_image": base_image,
                    "preview_expires_in_seconds": preview_expires_in_seconds,
                    "create_timeout_seconds": create_timeout_seconds,
                    **metadata,
                },
            )
            recipe_metadata["sandbox_verification"]["sandbox_run_id"] = str(sandbox_run.id)
            repair_loop["last_sandbox_run_id"] = str(sandbox_run.id)
            recipe_metadata["repair_loop"] = repair_loop
            recipe.metadata_json = recipe_metadata
            await session.commit()

            candidate_recipe = candidate_recipe_view(recipe, recipe_candidate, candidate_payload)
            try:
                sandbox_response, plan = await launch_recipe_sandbox(
                    recipe=candidate_recipe,
                    organization_id=organization_id,
                    preview_expires_in_seconds=preview_expires_in_seconds,
                    public=public,
                    create_timeout_seconds=create_timeout_seconds,
                    base_image=base_image,
                    keep_failed_sandbox=True,
                )
            except DaytonaSandboxLaunchError as exc:
                completed = datetime.now(timezone.utc)
                completed_at = completed.isoformat()
                recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
                working_sandbox = _working_sandbox_context(
                    sandbox=exc.sandbox,
                    previews=exc.previews,
                    sandbox_run_id=str(sandbox_run.id),
                    organization_id=organization_id,
                    recipe_id=recipe_id,
                    candidate_id=recipe_candidate.get("id"),
                    repair_loop_id=repair_loop_id,
                )
                sandbox_verification_failed = sandbox_verification_failed_metadata(
                    recipe_candidate=recipe_candidate,
                    started_at=started_at,
                    completed_at=completed_at,
                    elapsed_seconds=time.monotonic() - started_monotonic,
                    error=str(exc),
                )
                sandbox_verification_failed["sandbox_run_id"] = str(sandbox_run.id)
                if working_sandbox is not None:
                    sandbox_verification_failed["working_sandbox"] = working_sandbox
                recipe_metadata["sandbox_verification"] = sandbox_verification_failed
                repair_loop = _repair_loop_metadata(recipe_metadata, repair_loop_id=repair_loop_id)
                repair_loop.update(
                    {
                        "status": "repairing" if repair_count < max_attempts else "max_attempts_reached",
                        "stage": "candidate_verification_failed",
                        "current_candidate_id": recipe_candidate.get("id"),
                        "last_error": str(exc),
                        "last_sandbox_run_id": str(sandbox_run.id),
                        "verification_attempt_count": verification_count,
                        "repair_attempt_count": repair_count,
                        "updated_at": completed_at,
                    }
                )
                if working_sandbox is not None:
                    repair_loop["working_sandbox"] = working_sandbox
                    repair_loop["working_sandbox_id"] = working_sandbox.get("sandbox_id")
                    repair_loop["working_sandbox_run_id"] = working_sandbox.get("sandbox_run_id")
                recipe_metadata["repair_loop"] = repair_loop
                recipe_metadata["recipe_generation"] = {
                    **dict(recipe_metadata.get("recipe_generation") or {}),
                    "mode": "candidate_after_index",
                    "status": "verification_failed",
                    "stage": "repair_loop_candidate_verification_failed",
                    "candidate_id": recipe_candidate.get("id"),
                    "sandbox_run_id": str(sandbox_run.id),
                    "repair_loop_id": repair_loop_id,
                    "next_step": (
                        "repair_candidate_from_working_sandbox"
                        if repair_count < max_attempts and working_sandbox is not None
                        else "repair_candidate_from_failure_bundle"
                        if repair_count < max_attempts
                        else "review_failed_verification"
                    ),
                    "updated_at": completed_at,
                }
                recipe.metadata_json = recipe_metadata
                failure_bundle = recipe_candidate_repair_bundle(
                    recipe=recipe,
                    recipe_metadata=recipe_metadata,
                    recipe_candidate=recipe_candidate,
                    candidate_payload=candidate_payload,
                    sandbox_run=sandbox_run,
                    error=str(exc),
                    completed_at=completed_at,
                )
                _add_loop_context_to_repair_bundle(
                    failure_bundle,
                    repair_loop_id=repair_loop_id,
                    max_attempts=max_attempts,
                    repair_count=repair_count,
                    verification_count=verification_count,
                    working_sandbox=working_sandbox,
                )
                await sandbox_run_repo.mark_failed(
                    sandbox_run,
                    completed_at=completed,
                    error=str(exc),
                    failure_bundle=failure_bundle,
                    sandbox_id=working_sandbox.get("sandbox_id") if working_sandbox else None,
                    preview_url=working_sandbox.get("primary_preview_url") if working_sandbox else None,
                    preview_urls=working_sandbox.get("preview_urls") if working_sandbox else None,
                    launch_plan=sandbox_launch_plan_snapshot(plan) if "plan" in locals() else None,
                    metadata={
                        "stage": "repair_loop_candidate_verification_failed",
                        "repair_loop_id": repair_loop_id,
                        "working_sandbox_id": working_sandbox.get("sandbox_id") if working_sandbox else None,
                    },
                )
                await session.commit()

                if repair_count >= max_attempts:
                    await _mark_loop_terminal(
                        session=session,
                        recipe=recipe,
                        recipe_metadata=recipe_metadata,
                        repair_loop_id=repair_loop_id,
                        status="max_attempts_reached",
                        stage="repair_loop_stopped",
                        next_step="review_failed_verification",
                        updated_at=completed_at,
                    )
                    return

                repaired = await _run_repair_attempt(
                    session=session,
                    recipe=recipe,
                    recipe_metadata=recipe_metadata,
                    recipe_candidate=recipe_candidate,
                    sandbox_run=sandbox_run,
                    failure_bundle=failure_bundle,
                    repair_loop_id=repair_loop_id,
                    repair_count=repair_count,
                    verification_count=verification_count,
                    organization_id=organization_id,
                    recipe_id=recipe_id,
                    requested_by_user_id=requested_by_user_id,
                    metadata=metadata,
                    codebase_agent_client_factory=codebase_agent_client_factory,
                )
                repair_count += 1
                if not repaired:
                    return
                continue
            except (HobbesConfigError, DaytonaSandboxError, RuntimeError) as exc:
                completed = datetime.now(timezone.utc)
                completed_at = completed.isoformat()
                recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
                sandbox_verification_failed = sandbox_verification_failed_metadata(
                    recipe_candidate=recipe_candidate,
                    started_at=started_at,
                    completed_at=completed_at,
                    elapsed_seconds=time.monotonic() - started_monotonic,
                    error=str(exc),
                )
                sandbox_verification_failed["sandbox_run_id"] = str(sandbox_run.id)
                recipe_metadata["sandbox_verification"] = sandbox_verification_failed
                repair_loop = _repair_loop_metadata(recipe_metadata, repair_loop_id=repair_loop_id)
                repair_loop.update(
                    {
                        "status": "repairing" if repair_count < max_attempts else "max_attempts_reached",
                        "stage": "candidate_verification_failed",
                        "current_candidate_id": recipe_candidate.get("id"),
                        "last_error": str(exc),
                        "last_sandbox_run_id": str(sandbox_run.id),
                        "verification_attempt_count": verification_count,
                        "repair_attempt_count": repair_count,
                        "updated_at": completed_at,
                    }
                )
                recipe_metadata["repair_loop"] = repair_loop
                recipe_metadata["recipe_generation"] = {
                    **dict(recipe_metadata.get("recipe_generation") or {}),
                    "mode": "candidate_after_index",
                    "status": "verification_failed",
                    "stage": "repair_loop_candidate_verification_failed",
                    "candidate_id": recipe_candidate.get("id"),
                    "sandbox_run_id": str(sandbox_run.id),
                    "repair_loop_id": repair_loop_id,
                    "next_step": (
                        "repair_candidate_from_failure_bundle"
                        if repair_count < max_attempts
                        else "review_failed_verification"
                    ),
                    "updated_at": completed_at,
                }
                recipe.metadata_json = recipe_metadata
                failure_bundle = recipe_candidate_repair_bundle(
                    recipe=recipe,
                    recipe_metadata=recipe_metadata,
                    recipe_candidate=recipe_candidate,
                    candidate_payload=candidate_payload,
                    sandbox_run=sandbox_run,
                    error=str(exc),
                    completed_at=completed_at,
                )
                _add_loop_context_to_repair_bundle(
                    failure_bundle,
                    repair_loop_id=repair_loop_id,
                    max_attempts=max_attempts,
                    repair_count=repair_count,
                    verification_count=verification_count,
                    working_sandbox=None,
                )
                await sandbox_run_repo.mark_failed(
                    sandbox_run,
                    completed_at=completed,
                    error=str(exc),
                    failure_bundle=failure_bundle,
                    metadata={
                        "stage": "repair_loop_candidate_verification_failed",
                        "repair_loop_id": repair_loop_id,
                    },
                )
                await session.commit()

                if repair_count >= max_attempts:
                    await _mark_loop_terminal(
                        session=session,
                        recipe=recipe,
                        recipe_metadata=recipe_metadata,
                        repair_loop_id=repair_loop_id,
                        status="max_attempts_reached",
                        stage="repair_loop_stopped",
                        next_step="review_failed_verification",
                        updated_at=completed_at,
                    )
                    return

                repaired = await _run_repair_attempt(
                    session=session,
                    recipe=recipe,
                    recipe_metadata=recipe_metadata,
                    recipe_candidate=recipe_candidate,
                    sandbox_run=sandbox_run,
                    failure_bundle=failure_bundle,
                    repair_loop_id=repair_loop_id,
                    repair_count=repair_count,
                    verification_count=verification_count,
                    organization_id=organization_id,
                    recipe_id=recipe_id,
                    requested_by_user_id=requested_by_user_id,
                    metadata=metadata,
                    codebase_agent_client_factory=codebase_agent_client_factory,
                )
                repair_count += 1
                if not repaired:
                    return
                continue

            completed = datetime.now(timezone.utc)
            completed_at = completed.isoformat()
            recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
            sandbox_verification = sandbox_verification_passed_metadata(
                recipe_candidate=recipe_candidate,
                sandbox_response=sandbox_response,
                plan=plan,
                started_at=started_at,
                completed_at=completed_at,
                elapsed_seconds=time.monotonic() - started_monotonic,
            )
            sandbox_verification["sandbox_run_id"] = str(sandbox_run.id)
            recipe_metadata["sandbox_verification"] = sandbox_verification
            repair_loop = _repair_loop_metadata(recipe_metadata, repair_loop_id=repair_loop_id)
            repair_loop.update(
                {
                    "status": "passed_pending_human_review",
                    "stage": "candidate_verified",
                    "current_candidate_id": recipe_candidate.get("id"),
                    "last_sandbox_run_id": str(sandbox_run.id),
                    "verification_attempt_count": verification_count,
                    "repair_attempt_count": repair_count,
                    "completed_at": completed_at,
                    "updated_at": completed_at,
                    "next_step": "review_and_promote_verified_candidate",
                }
            )
            recipe_metadata["repair_loop"] = repair_loop
            recipe_metadata["recipe_generation"] = {
                **dict(recipe_metadata.get("recipe_generation") or {}),
                "mode": "candidate_after_index",
                "status": "candidate_verified_pending_promotion",
                "stage": "candidate_verified",
                "candidate_id": recipe_candidate.get("id"),
                "sandbox_run_id": str(sandbox_run.id),
                "repair_loop_id": repair_loop_id,
                "next_step": "review_and_promote_verified_candidate",
                "updated_at": completed_at,
            }
            recipe.metadata_json = recipe_metadata
            await sandbox_run_repo.mark_passed(
                sandbox_run,
                completed_at=completed,
                sandbox_id=sandbox_response.sandbox_id,
                preview_url=sandbox_response.preview.url if sandbox_response.preview else None,
                preview_urls=sandbox_preview_snapshots(sandbox_response),
                launch_plan=sandbox_launch_plan_snapshot(plan),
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
                    "repair_loop_id": repair_loop_id,
                    "elapsed_seconds": round(time.monotonic() - started_monotonic, 3),
                },
            )
            await session.commit()
            return
    except Exception as exc:
        await session.rollback()
        logger.exception("Repo demo repair loop failed: %s", repair_loop_id)
        await _persist_loop_failure(
            session=session,
            recipe_id=recipe_id,
            organization_id=organization_id,
            repair_loop_id=repair_loop_id,
            error=str(exc),
        )
    finally:
        await session.close()


async def _run_repair_attempt(
    *,
    session: Any,
    recipe: Any,
    recipe_metadata: dict[str, Any],
    recipe_candidate: dict[str, Any],
    sandbox_run: Any,
    failure_bundle: dict[str, Any],
    repair_loop_id: str,
    repair_count: int,
    verification_count: int,
    organization_id: str,
    recipe_id: str,
    requested_by_user_id: str | None,
    metadata: dict[str, Any],
    codebase_agent_client_factory: CodebaseAgentClientFactory,
) -> bool:
    requested_at = datetime.now(timezone.utc).isoformat()
    repair_loop = _repair_loop_metadata(recipe_metadata, repair_loop_id=repair_loop_id)
    repair_loop.update(
        {
            "status": "repairing",
            "stage": "candidate_repairing",
            "current_candidate_id": recipe_candidate.get("id"),
            "repair_attempt_count": repair_count,
            "verification_attempt_count": verification_count,
            "updated_at": requested_at,
        }
    )
    recipe_metadata["repair_loop"] = repair_loop
    recipe_metadata["recipe_generation"] = {
        **dict(recipe_metadata.get("recipe_generation") or {}),
        "mode": "candidate_after_index",
        "status": "candidate_repairing",
        "stage": "repair_loop_candidate_repairing",
        "candidate_id": recipe_candidate.get("id"),
        "sandbox_run_id": str(sandbox_run.id),
        "repair_loop_id": repair_loop_id,
        "next_step": "wait_for_codebase_agent_repair",
        "updated_at": requested_at,
    }
    recipe.metadata_json = recipe_metadata
    await session.commit()

    repair_environment = failure_bundle.get("repair_environment")
    if not isinstance(repair_environment, dict):
        repair_environment = {}

    try:
        agent_response = await codebase_agent_client_factory().repair_recipe_candidate(
            repair_bundle=failure_bundle,
            metadata={
                **metadata,
                "source": "hobbes_backend_repo_demo_candidate_repair_loop",
                "organization_id": organization_id,
                "recipe_id": recipe_id,
                "candidate_id": recipe_candidate.get("id"),
                "sandbox_run_id": str(sandbox_run.id),
                "repair_loop_id": repair_loop_id,
                "loop_repair_attempt": repair_count + 1,
                "loop_verification_attempt": verification_count,
                "repair_environment": repair_environment,
                "requested_by_user_id": requested_by_user_id,
            },
        )
    except (CodebaseAgentClientNotConfigured, CodebaseAgentClientError) as exc:
        completed_at = datetime.now(timezone.utc).isoformat()
        await _mark_loop_terminal(
            session=session,
            recipe=recipe,
            recipe_metadata=recipe_metadata,
            repair_loop_id=repair_loop_id,
            status="failed",
            stage="candidate_repair_request_failed",
            next_step="review_repair_request_failure",
            updated_at=completed_at,
            error=str(exc),
        )
        return False

    completed_at = datetime.now(timezone.utc).isoformat()
    agent_status = str(agent_response.get("status") or "").strip().lower()
    if agent_status not in {"repaired", "blocked", "no_change"}:
        await _mark_loop_terminal(
            session=session,
            recipe=recipe,
            recipe_metadata=recipe_metadata,
            repair_loop_id=repair_loop_id,
            status="failed",
            stage="candidate_repair_invalid_response",
            next_step="review_repair_request_failure",
            updated_at=completed_at,
            error="Codebase-agent repair returned an invalid status.",
        )
        return False

    new_candidate: dict[str, Any] | None = None
    if agent_status == "repaired":
        try:
            repaired_payload = validate_repaired_candidate_payload(
                agent_response.get("revised_candidate") or agent_response.get("candidate")
            )
        except Exception as exc:
            await _mark_loop_terminal(
                session=session,
                recipe=recipe,
                recipe_metadata=recipe_metadata,
                repair_loop_id=repair_loop_id,
                status="failed",
                stage="candidate_repair_invalid_candidate",
                next_step="review_repair_request_failure",
                updated_at=completed_at,
                error=str(exc),
            )
            return False
        new_candidate = build_candidate_metadata_from_repair(
            current_candidate=recipe_candidate,
            repaired_candidate_payload=repaired_payload,
            repair_attempt_id=str(uuid4()),
            repaired_at=completed_at,
            agent_response=agent_response,
        )
        repair_attempt_id = new_candidate["repair"]["attempt_id"]
    else:
        repair_attempt_id = str(uuid4())

    repair_attempts = recipe_metadata.get("repair_attempts")
    if not isinstance(repair_attempts, list):
        repair_attempts = []
    repair_attempt = {
        "id": repair_attempt_id,
        "status": agent_status,
        "requested_at": requested_at,
        "completed_at": completed_at,
        "candidate_id": recipe_candidate.get("id"),
        "new_candidate_id": new_candidate.get("id") if new_candidate else None,
        "sandbox_run_id": str(sandbox_run.id),
        "repo_index_id": recipe_candidate.get("repo_index_id"),
        "repair_loop_id": repair_loop_id,
        "loop_repair_attempt": repair_count + 1,
        "loop_verification_attempt": verification_count,
        "change_summary": agent_response.get("change_summary"),
        "commands_changed": agent_response.get("commands_changed") or [],
        "confidence": agent_response.get("confidence"),
        "blockers": agent_response.get("blockers") or [],
        "evidence": agent_response.get("evidence") or [],
        "model": agent_response.get("model"),
        "usage": agent_response.get("usage") or {},
        "metadata": metadata,
    }
    repair_attempts.append(repair_attempt)
    recipe_metadata["repair_attempts"] = repair_attempts

    if new_candidate is None:
        recipe_metadata["recipe_generation"] = {
            **dict(recipe_metadata.get("recipe_generation") or {}),
            "mode": "candidate_after_index",
            "status": f"candidate_repair_{agent_status}",
            "stage": "repair_loop_candidate_repair_finished",
            "candidate_id": recipe_candidate.get("id"),
            "repair_attempt_id": repair_attempt_id,
            "repair_loop_id": repair_loop_id,
            "sandbox_run_id": str(sandbox_run.id),
            "next_step": "review_repair_result",
            "updated_at": completed_at,
        }
        await _mark_loop_terminal(
            session=session,
            recipe=recipe,
            recipe_metadata=recipe_metadata,
            repair_loop_id=repair_loop_id,
            status=agent_status,
            stage="candidate_repair_finished",
            next_step="review_repair_result",
            updated_at=completed_at,
        )
        return False

    recipe_metadata["recipe_candidate"] = new_candidate
    recipe_metadata["sandbox_verification"] = sandbox_verification_metadata_for_candidate(
        recipe=recipe,
        recipe_candidate=new_candidate,
        updated_at=completed_at,
    )
    repair_loop = _repair_loop_metadata(recipe_metadata, repair_loop_id=repair_loop_id)
    repair_loop.update(
        {
            "status": "running",
            "stage": "candidate_repaired",
            "current_candidate_id": new_candidate.get("id"),
            "latest_repair_attempt_id": repair_attempt_id,
            "repair_attempt_count": repair_count + 1,
            "verification_attempt_count": verification_count,
            "updated_at": completed_at,
            "next_step": "verify_repaired_candidate",
        }
    )
    recipe_metadata["repair_loop"] = repair_loop
    recipe_metadata["recipe_generation"] = {
        **dict(recipe_metadata.get("recipe_generation") or {}),
        "mode": "candidate_after_index",
        "status": "candidate_repaired_ready_for_verification",
        "stage": "candidate_repaired",
        "candidate_id": new_candidate.get("id"),
        "previous_candidate_id": recipe_candidate.get("id"),
        "repair_attempt_id": repair_attempt_id,
        "repair_loop_id": repair_loop_id,
        "sandbox_run_id": str(sandbox_run.id),
        "next_step": "auto_verify_repaired_candidate",
        "updated_at": completed_at,
    }
    recipe.metadata_json = recipe_metadata
    await session.commit()
    return True


async def _mark_loop_terminal(
    *,
    session: Any,
    recipe: Any,
    recipe_metadata: dict[str, Any],
    repair_loop_id: str,
    status: str,
    stage: str,
    next_step: str,
    updated_at: str,
    error: str | None = None,
) -> None:
    repair_loop = _repair_loop_metadata(recipe_metadata, repair_loop_id=repair_loop_id)
    repair_loop.update(
        {
            "status": status,
            "stage": stage,
            "updated_at": updated_at,
            "completed_at": updated_at,
            "next_step": next_step,
        }
    )
    if error:
        repair_loop["last_error"] = error
    recipe_metadata["repair_loop"] = repair_loop
    recipe_metadata["recipe_generation"] = {
        **dict(recipe_metadata.get("recipe_generation") or {}),
        "mode": "candidate_after_index",
        "status": f"repair_loop_{status}",
        "stage": stage,
        "repair_loop_id": repair_loop_id,
        "next_step": next_step,
        "updated_at": updated_at,
    }
    recipe.metadata_json = recipe_metadata
    await session.commit()


async def _persist_loop_failure(
    *,
    session: Any,
    recipe_id: str,
    organization_id: str,
    repair_loop_id: str,
    error: str,
) -> None:
    try:
        recipe_repo = DaytonaDemoRecipeRepository(session)
        recipe = await recipe_repo.get_for_org(
            recipe_id=recipe_id,
            organization_id=organization_id,
        )
        if recipe is None:
            return
        recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
        await _mark_loop_terminal(
            session=session,
            recipe=recipe,
            recipe_metadata=recipe_metadata,
            repair_loop_id=repair_loop_id,
            status="failed",
            stage="repair_loop_failed",
            next_step="review_repair_loop_failure",
            updated_at=datetime.now(timezone.utc).isoformat(),
            error=error,
        )
    except Exception:
        await session.rollback()


def _repair_loop_metadata(
    recipe_metadata: dict[str, Any],
    *,
    repair_loop_id: str,
) -> dict[str, Any]:
    repair_loop = recipe_metadata.get("repair_loop")
    if not isinstance(repair_loop, dict) or repair_loop.get("id") != repair_loop_id:
        repair_loop = {"id": repair_loop_id}
    return dict(repair_loop)


def _add_loop_context_to_repair_bundle(
    repair_bundle: dict[str, Any],
    *,
    repair_loop_id: str,
    max_attempts: int,
    repair_count: int,
    verification_count: int,
    working_sandbox: dict[str, Any] | None,
) -> None:
    constraints = repair_bundle.get("constraints")
    if not isinstance(constraints, dict):
        constraints = {}
    constraints.update(
        {
            "max_repair_attempts": max_attempts,
            "attempt_count": repair_count,
            "repair_loop_id": repair_loop_id,
        }
    )
    repair_bundle["constraints"] = constraints
    repair_bundle["repair_loop"] = {
        "id": repair_loop_id,
        "repair_attempt_count": repair_count,
        "verification_attempt_count": verification_count,
    }
    if working_sandbox is None:
        repair_bundle["repair_environment"] = {
            "mode": "failure_bundle_only",
            "provider": "daytona",
            "allow_experiments": False,
            "final_clean_verification_required": True,
        }
        return

    repair_environment = {
        "mode": "reuse_existing_daytona_sandbox",
        "provider": "daytona",
        "sandbox_id": working_sandbox.get("sandbox_id"),
        "sandbox_run_id": working_sandbox.get("sandbox_run_id"),
        "organization_id": working_sandbox.get("organization_id"),
        "recipe_id": working_sandbox.get("recipe_id"),
        "candidate_id": working_sandbox.get("candidate_id"),
        "repair_loop_id": repair_loop_id,
        "workspace_dir": "/workspace",
        "repo_dir": "/workspace/app",
        "allow_experiments": True,
        "persist_recipe_changes_only": True,
        "final_clean_verification_required": True,
        "notes": [
            "Use this Daytona sandbox as the mutable working environment for diagnosis and experiments.",
            "Do not treat installed packages or file mutations in this sandbox as the final artifact.",
            "Return a revised recipe candidate that can pass in a fresh clean sandbox.",
        ],
    }
    execution = repair_bundle.get("execution")
    if not isinstance(execution, dict):
        execution = {}
    execution["working_sandbox"] = working_sandbox
    repair_bundle["execution"] = execution
    repair_bundle["repair_loop"]["working_sandbox"] = working_sandbox
    repair_bundle["repair_environment"] = repair_environment


def _working_sandbox_context(
    *,
    sandbox: DaytonaSandboxSummary | None,
    previews: list[DaytonaPreview],
    sandbox_run_id: str,
    organization_id: str,
    recipe_id: str,
    candidate_id: Any,
    repair_loop_id: str,
) -> dict[str, Any] | None:
    if sandbox is None or not sandbox.sandbox_id:
        return None

    preview_urls = [
        {
            "url": preview.url,
            "expires_in_seconds": preview.expires_in_seconds,
            "service_name": preview.service_name,
            "port": preview.port,
        }
        for preview in previews
    ]
    return {
        "provider": "daytona",
        "sandbox_id": sandbox.sandbox_id,
        "sandbox_run_id": sandbox_run_id,
        "organization_id": organization_id,
        "recipe_id": recipe_id,
        "candidate_id": candidate_id,
        "repair_loop_id": repair_loop_id,
        "name": sandbox.name,
        "state": sandbox.state,
        "labels": sandbox.labels,
        "metadata": sandbox.metadata,
        "preview_urls": preview_urls,
        "primary_preview_url": preview_urls[0]["url"] if preview_urls else None,
        "workspace_dir": "/workspace",
        "repo_dir": "/workspace/app",
        "purpose": "agent_repair_working_sandbox",
    }
