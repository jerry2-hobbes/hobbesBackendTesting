"""Background sandbox verification workflow for repo demo recipe candidates."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, MutableSet
from datetime import datetime, timezone
from typing import Any

from db.database_service import database_service
from db.repositories.daytona_demo_recipe_repository import DaytonaDemoRecipeRepository
from db.repositories.daytona_sandbox_run_repository import DaytonaSandboxRunRepository

from .repo_demo_recipe_metadata import (
    candidate_recipe_view,
    recipe_candidate_payload,
    recipe_candidate_repair_bundle,
    sandbox_launch_plan_snapshot,
    sandbox_verification_failed_metadata,
    sandbox_verification_passed_metadata,
    sandbox_verification_running_metadata,
)
from .response_builders import sandbox_preview_snapshots
from .schemas import DaytonaSandboxResponse

LaunchRecipeSandbox = Callable[..., Awaitable[tuple[DaytonaSandboxResponse, dict[str, Any]]]]


async def new_repo_demo_session() -> Any:
    await database_service._ensure_connected()
    if database_service.database_type != "postgres":
        raise RuntimeError("PostgreSQL session requested but database type is not postgres")
    session_factory = database_service.database.get_session_factory()
    return session_factory()


def schedule_recipe_candidate_verification_run(
    *,
    recipe_id: str,
    organization_id: str,
    sandbox_run_id: str,
    preview_expires_in_seconds: int,
    public: bool,
    create_timeout_seconds: int,
    base_image: str,
    launch_recipe_sandbox: LaunchRecipeSandbox,
    background_tasks: MutableSet[asyncio.Task],
    logger: logging.Logger,
) -> None:
    task = asyncio.create_task(
        execute_recipe_candidate_verification_run(
            recipe_id=recipe_id,
            organization_id=organization_id,
            sandbox_run_id=sandbox_run_id,
            preview_expires_in_seconds=preview_expires_in_seconds,
            public=public,
            create_timeout_seconds=create_timeout_seconds,
            base_image=base_image,
            launch_recipe_sandbox=launch_recipe_sandbox,
            logger=logger,
        )
    )

    def _log_task_error(done: asyncio.Task) -> None:
        try:
            done.result()
        except asyncio.CancelledError:
            logger.warning("Repo demo sandbox verification task was cancelled: %s", sandbox_run_id)
        except Exception:
            logger.exception("Repo demo sandbox verification task failed unexpectedly: %s", sandbox_run_id)

    task.add_done_callback(_log_task_error)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)


async def execute_recipe_candidate_verification_run(
    *,
    recipe_id: str,
    organization_id: str,
    sandbox_run_id: str,
    preview_expires_in_seconds: int,
    public: bool,
    create_timeout_seconds: int,
    base_image: str,
    launch_recipe_sandbox: LaunchRecipeSandbox,
    logger: logging.Logger,
) -> None:
    session = await new_repo_demo_session()
    started = datetime.now(timezone.utc)
    started_at = started.isoformat()
    started_monotonic = time.monotonic()

    try:
        recipe_repo = DaytonaDemoRecipeRepository(session)
        sandbox_run_repo = DaytonaSandboxRunRepository(session)
        recipe = await recipe_repo.get_for_org(
            recipe_id=recipe_id,
            organization_id=organization_id,
        )
        sandbox_run = await sandbox_run_repo.get_for_org(
            run_id=sandbox_run_id,
            organization_id=organization_id,
        )
        if recipe is None or sandbox_run is None:
            logger.warning(
                "Skipping repo demo verification run %s because recipe/run disappeared",
                sandbox_run_id,
            )
            return

        recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {})
        recipe_candidate, candidate_payload = recipe_candidate_payload(recipe_metadata)
        if recipe_candidate.get("id") != sandbox_run.candidate_id:
            raise RuntimeError("Sandbox run candidate does not match the current recipe candidate.")

        sandbox_verification_running = sandbox_verification_running_metadata(
            recipe_candidate=recipe_candidate,
            started_at=started_at,
        )
        sandbox_verification_running["sandbox_run_id"] = sandbox_run_id
        recipe_metadata["sandbox_verification"] = sandbox_verification_running
        recipe_metadata["recipe_generation"] = {
            **dict(recipe_metadata.get("recipe_generation") or {}),
            "mode": "candidate_after_index",
            "status": "verification_running",
            "stage": "candidate_verification",
            "candidate_id": recipe_candidate.get("id"),
            "sandbox_run_id": sandbox_run_id,
            "next_step": "wait_for_candidate_sandbox_verification_result",
            "updated_at": started_at,
        }
        recipe.metadata_json = recipe_metadata
        await sandbox_run_repo.mark_running(
            sandbox_run,
            started_at=started,
            metadata={
                "stage": "candidate_verification",
                "started_at": started_at,
            },
        )
        await session.commit()

        candidate_recipe = candidate_recipe_view(recipe, recipe_candidate, candidate_payload)
        sandbox_response, plan = await launch_recipe_sandbox(
            recipe=candidate_recipe,
            organization_id=organization_id,
            preview_expires_in_seconds=preview_expires_in_seconds,
            public=public,
            create_timeout_seconds=create_timeout_seconds,
            base_image=base_image,
        )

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
        sandbox_verification["sandbox_run_id"] = sandbox_run_id
        recipe_metadata["sandbox_verification"] = sandbox_verification
        recipe_metadata["recipe_generation"] = {
            **dict(recipe_metadata.get("recipe_generation") or {}),
            "mode": "candidate_after_index",
            "status": "candidate_verified_pending_promotion",
            "stage": "candidate_verified",
            "candidate_id": recipe_candidate.get("id"),
            "sandbox_run_id": sandbox_run_id,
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
                "elapsed_seconds": round(time.monotonic() - started_monotonic, 3),
            },
        )
        await session.commit()
    except Exception as exc:
        await session.rollback()
        completed = datetime.now(timezone.utc)
        completed_at = completed.isoformat()
        try:
            recipe_repo = DaytonaDemoRecipeRepository(session)
            sandbox_run_repo = DaytonaSandboxRunRepository(session)
            recipe = await recipe_repo.get_for_org(
                recipe_id=recipe_id,
                organization_id=organization_id,
            )
            sandbox_run = await sandbox_run_repo.get_for_org(
                run_id=sandbox_run_id,
                organization_id=organization_id,
            )
            recipe_metadata = dict(getattr(recipe, "metadata_json", None) or {}) if recipe else {}
            recipe_candidate = recipe_metadata.get("recipe_candidate")
            if not isinstance(recipe_candidate, dict):
                recipe_candidate = {
                    "id": getattr(sandbox_run, "candidate_id", None),
                    "repo_index_id": getattr(sandbox_run, "repo_index_id", None),
                }
            candidate_payload = recipe_candidate.get("candidate") if isinstance(recipe_candidate, dict) else {}
            if not isinstance(candidate_payload, dict):
                candidate_payload = {}
            sandbox_verification_failed = sandbox_verification_failed_metadata(
                recipe_candidate=recipe_candidate,
                started_at=started_at,
                completed_at=completed_at,
                elapsed_seconds=time.monotonic() - started_monotonic,
                error=str(exc),
            )
            sandbox_verification_failed["sandbox_run_id"] = sandbox_run_id
            if recipe is not None:
                recipe_metadata["sandbox_verification"] = sandbox_verification_failed
                recipe_metadata["recipe_generation"] = {
                    **dict(recipe_metadata.get("recipe_generation") or {}),
                    "mode": "candidate_after_index",
                    "status": "verification_failed",
                    "stage": "candidate_verification_failed",
                    "candidate_id": recipe_candidate.get("id"),
                    "sandbox_run_id": sandbox_run_id,
                    "next_step": "revise_recipe_candidate_with_sandbox_logs",
                    "updated_at": completed_at,
                }
                recipe.metadata_json = recipe_metadata
            if sandbox_run is not None:
                failure_bundle = (
                    recipe_candidate_repair_bundle(
                        recipe=recipe,
                        recipe_metadata=recipe_metadata,
                        recipe_candidate=recipe_candidate,
                        candidate_payload=candidate_payload,
                        sandbox_run=sandbox_run,
                        error=str(exc),
                        completed_at=completed_at,
                    )
                    if recipe is not None
                    else {
                        "schema_version": 1,
                        "stage": "candidate_verification_failed",
                        "error": str(exc),
                        "candidate_id": recipe_candidate.get("id"),
                        "repo_index_id": recipe_candidate.get("repo_index_id"),
                        "recipe_id": recipe_id,
                    }
                )
                await sandbox_run_repo.mark_failed(
                    sandbox_run,
                    completed_at=completed,
                    error=str(exc),
                    failure_bundle=failure_bundle,
                )
            await session.commit()
        except Exception:
            await session.rollback()
            logger.exception("Failed to persist repo demo verification failure: %s", sandbox_run_id)
        logger.exception("Repo demo candidate sandbox verification failed: %s", sandbox_run_id)
    finally:
        await session.close()
