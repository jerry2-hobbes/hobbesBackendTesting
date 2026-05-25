"""Recipe metadata builders for repo-demo candidate generation and verification."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, status

from .repo_demo_workflow import (
    candidate_config_repair_snapshot,
    candidate_payload_review_snapshot,
    candidate_review_snapshot,
    string_keys,
)
from .schemas import DaytonaSandboxResponse, DaytonaSandboxRunResponse


def recipe_requested_by(current_user: Any | None, fallback: str = "hobbes_backend") -> str:
    if current_user is not None and getattr(current_user, "id", None) is not None:
        return str(current_user.id)
    return fallback


def recipe_indexing_metadata(
    *,
    recipe: Any,
    organization_id: str,
    recipe_id: str,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    metadata = {
        "source": "hobbes_backend_repo_demo_recipe",
        "organization_id": organization_id,
        "recipe_id": recipe_id,
        "repo_provider": getattr(recipe, "repo_provider", None),
        "repo_full_name": getattr(recipe, "repo_full_name", None),
        "github_installation_id": getattr(recipe, "github_installation_id", None),
        "github_repository_id": getattr(recipe, "github_repository_id", None),
        "root_dir": getattr(recipe, "root_dir", None),
    }
    metadata.update(extra_metadata or {})
    return metadata


def code_indexing_metadata_from_job(
    indexing_job: dict[str, Any],
    *,
    trigger: str,
    submitted_at: str,
) -> dict[str, Any]:
    return {
        "job_id": indexing_job.get("id"),
        "status": indexing_job.get("status"),
        "repo_index_id": indexing_job.get("repo_index_id"),
        "submitted_at": submitted_at,
        "trigger": trigger,
    }


def recipe_generation_metadata_for_index_status(
    *,
    current: dict[str, Any] | None,
    code_indexing: dict[str, Any],
    updated_at: str,
) -> dict[str, Any]:
    generation = dict(current or {})
    generation.setdefault("mode", "candidate_after_index")
    generation.setdefault("candidate_status", "not_started")
    if generation.get("candidate_status") == "generated" or generation.get("status") in {
        "candidate_ready_for_verification",
        "verification_running",
        "verification_failed",
        "verified",
    }:
        generation["updated_at"] = updated_at
        return generation

    indexing_status = str(code_indexing.get("status") or "").lower()
    if indexing_status == "complete" and code_indexing.get("repo_index_id"):
        generation.update(
            {
                "status": "ready_for_recipe_candidate",
                "stage": "index_complete",
                "repo_index_id": code_indexing.get("repo_index_id"),
                "next_step": "generate_recipe_candidate_from_completed_index",
            }
        )
    elif indexing_status in {"failed", "error"}:
        generation.update(
            {
                "status": "index_failed",
                "stage": "index_failed",
                "next_step": "fix_indexing_failure_before_recipe_generation",
            }
        )
    elif code_indexing.get("job_id"):
        generation.update(
            {
                "status": "indexing",
                "stage": "indexing",
                "next_step": "wait_for_completed_index_then_generate_recipe_candidate",
            }
        )
    else:
        generation.update(
            {
                "status": "index_not_submitted",
                "stage": "index_submission_missing",
                "next_step": "submit_indexing_job_before_recipe_generation",
            }
        )

    generation["updated_at"] = updated_at
    return generation


def recipe_candidate_metadata_from_response(
    candidate_response: dict[str, Any],
    *,
    recipe_id: str,
    generated_at: str,
) -> dict[str, Any]:
    candidate_payload = candidate_response.get("candidate")
    if not isinstance(candidate_payload, dict):
        candidate_payload = {}

    return {
        "id": str(uuid4()),
        "recipe_id": recipe_id,
        "status": "generated",
        "generated_at": generated_at,
        "repo_index_id": candidate_response.get("repo_index_id"),
        "repo_url": candidate_response.get("repo_url"),
        "commit_sha": candidate_response.get("commit_sha"),
        "branch": candidate_response.get("branch"),
        "source": candidate_response.get("candidate_source") or "code_indexing",
        "model": candidate_response.get("model"),
        "usage": candidate_response.get("usage") or {},
        "confidence": candidate_payload.get("confidence"),
        "candidate_status": candidate_payload.get("status"),
        "candidate": candidate_payload,
        "evidence_summary": candidate_response.get("evidence_summary") or {},
    }


def recipe_generation_metadata_for_candidate(
    *,
    current: dict[str, Any] | None,
    recipe_candidate: dict[str, Any],
    updated_at: str,
) -> dict[str, Any]:
    generation = dict(current or {})
    generation.update(
        {
            "mode": "candidate_after_index",
            "status": "candidate_ready_for_verification",
            "stage": "candidate_generated",
            "candidate_status": "generated",
            "candidate_id": recipe_candidate.get("id"),
            "repo_index_id": recipe_candidate.get("repo_index_id"),
            "next_step": "run_sandbox_verification_loop",
            "updated_at": updated_at,
        }
    )
    return generation


def sandbox_verification_metadata_for_candidate(
    *,
    recipe: Any,
    recipe_candidate: dict[str, Any],
    updated_at: str,
) -> dict[str, Any]:
    candidate_payload = recipe_candidate.get("candidate")
    if not isinstance(candidate_payload, dict):
        candidate_payload = {}
    return {
        "status": "not_started",
        "stage": "candidate_ready",
        "candidate_id": recipe_candidate.get("id"),
        "recipe_id": str(getattr(recipe, "id", "")),
        "repo_url": getattr(recipe, "repo_url", None),
        "branch": getattr(recipe, "branch", None),
        "package_manager": candidate_payload.get("package_manager"),
        "input_contract": {
            "config_path": "metadata.recipe_candidate.candidate.config",
            "env_template_path": "metadata.recipe_candidate.candidate.env_template",
            "demo_path": "metadata.recipe_candidate.candidate.demo",
            "evidence_path": "metadata.recipe_candidate.candidate.evidence",
        },
        "next_step": "agent_runs_candidate_in_sandbox_and_updates_recipe",
        "updated_at": updated_at,
    }


def recipe_candidate_payload(recipe_metadata: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    recipe_candidate = recipe_metadata.get("recipe_candidate")
    if not isinstance(recipe_candidate, dict):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Generate a recipe candidate before running candidate verification.",
        )
    candidate_payload = recipe_candidate.get("candidate")
    if not isinstance(candidate_payload, dict):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Recipe candidate is missing candidate payload.",
        )
    config = candidate_payload.get("config")
    if not isinstance(config, dict) or not isinstance(config.get("services"), dict) or not config["services"]:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Recipe candidate must include config.services before verification.",
        )
    return recipe_candidate, candidate_payload


def candidate_recipe_view(recipe: Any, recipe_candidate: dict[str, Any], candidate_payload: dict[str, Any]) -> Any:
    return SimpleNamespace(
        id=getattr(recipe, "id", None),
        organization_id=getattr(recipe, "organization_id", None),
        created_by_user_id=getattr(recipe, "created_by_user_id", None),
        name=getattr(recipe, "name", None),
        repo_provider=getattr(recipe, "repo_provider", None),
        repo_url=getattr(recipe, "repo_url", None),
        repo_full_name=getattr(recipe, "repo_full_name", None),
        github_installation_id=getattr(recipe, "github_installation_id", None),
        github_repository_id=getattr(recipe, "github_repository_id", None),
        branch=recipe_candidate.get("branch") or getattr(recipe, "branch", None),
        root_dir=getattr(recipe, "root_dir", None),
        package_manager=candidate_payload.get("package_manager") or getattr(recipe, "package_manager", "npm"),
        config_json=candidate_payload.get("config") or {},
        env_template_json=candidate_payload.get("env_template") or {},
        demo_json=candidate_payload.get("demo") or {},
        metadata_json=getattr(recipe, "metadata_json", None) or {},
    )


def sandbox_verification_running_metadata(
    *,
    recipe_candidate: dict[str, Any],
    started_at: str,
) -> dict[str, Any]:
    return {
        "status": "running",
        "stage": "sandbox_launching",
        "candidate_id": recipe_candidate.get("id"),
        "repo_index_id": recipe_candidate.get("repo_index_id"),
        "started_at": started_at,
        "updated_at": started_at,
        "next_step": "wait_for_candidate_sandbox_verification_result",
    }


def sandbox_verification_queued_metadata(
    *,
    recipe_candidate: dict[str, Any],
    sandbox_run_id: str,
    queued_at: str,
) -> dict[str, Any]:
    return {
        "status": "queued",
        "stage": "sandbox_verification_queued",
        "candidate_id": recipe_candidate.get("id"),
        "repo_index_id": recipe_candidate.get("repo_index_id"),
        "sandbox_run_id": sandbox_run_id,
        "queued_at": queued_at,
        "updated_at": queued_at,
        "next_step": "poll_candidate_sandbox_verification_result",
    }


def sandbox_verification_passed_metadata(
    *,
    recipe_candidate: dict[str, Any],
    sandbox_response: DaytonaSandboxResponse,
    plan: dict[str, Any],
    started_at: str,
    completed_at: str,
    elapsed_seconds: float,
) -> dict[str, Any]:
    return {
        "status": "passed",
        "stage": "candidate_verified",
        "candidate_id": recipe_candidate.get("id"),
        "repo_index_id": recipe_candidate.get("repo_index_id"),
        "started_at": started_at,
        "completed_at": completed_at,
        "updated_at": completed_at,
        "elapsed_seconds": round(elapsed_seconds, 3),
        "sandbox": sandbox_response.model_dump(mode="json"),
        "launch_plan": sandbox_launch_plan_snapshot(plan),
        "next_step": "review_and_promote_verified_candidate",
    }


def sandbox_verification_failed_metadata(
    *,
    recipe_candidate: dict[str, Any],
    started_at: str,
    completed_at: str,
    elapsed_seconds: float,
    error: str,
) -> dict[str, Any]:
    return {
        "status": "failed",
        "stage": "candidate_verification_failed",
        "candidate_id": recipe_candidate.get("id"),
        "repo_index_id": recipe_candidate.get("repo_index_id"),
        "started_at": started_at,
        "completed_at": completed_at,
        "updated_at": completed_at,
        "elapsed_seconds": round(elapsed_seconds, 3),
        "error": error,
        "next_step": "revise_recipe_candidate_with_sandbox_logs",
    }


def candidate_string_dict(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): "" if val is None else str(val) for key, val in value.items()}


def preview_url_from_sandbox_verification(sandbox_verification: dict[str, Any]) -> str | None:
    sandbox = sandbox_verification.get("sandbox")
    if not isinstance(sandbox, dict):
        return None
    preview = sandbox.get("preview")
    if isinstance(preview, dict) and preview.get("url"):
        return str(preview["url"])
    previews = sandbox.get("previews")
    if isinstance(previews, list):
        for item in previews:
            if isinstance(item, dict) and item.get("url"):
                return str(item["url"])
    return None


def sandbox_launch_plan_snapshot(plan: dict[str, Any]) -> dict[str, Any]:
    def without_secret_env(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        snapshot = {key: item for key, item in value.items() if key != "env_vars"}
        env_vars = value.get("env_vars")
        if isinstance(env_vars, dict):
            snapshot["env_var_keys"] = sorted(str(key) for key in env_vars.keys())
        return snapshot

    repositories: list[dict[str, Any]] = []
    for repository in plan.get("repositories") or []:
        if not isinstance(repository, dict):
            continue
        snapshot = {key: value for key, value in repository.items() if key != "auth"}
        auth = repository.get("auth")
        if isinstance(auth, dict) and auth.get("type"):
            snapshot["auth_type"] = str(auth["type"])
        repositories.append(snapshot)

    return {
        "repositories": repositories,
        "setup_steps": [without_secret_env(step) for step in plan.get("setup_steps") or []],
        "services": [without_secret_env(service) for service in plan.get("services") or []],
        "env_var_keys": sorted(str(key) for key in (plan.get("env_vars") or {}).keys()),
        "demo": plan.get("demo") or {},
    }


def recipe_candidate_repair_bundle(
    *,
    recipe: Any,
    recipe_metadata: dict[str, Any],
    recipe_candidate: dict[str, Any],
    candidate_payload: dict[str, Any],
    sandbox_run: Any,
    error: str | None = None,
    completed_at: str | None = None,
) -> dict[str, Any]:
    sandbox_run_response = DaytonaSandboxRunResponse(**sandbox_run.to_dict()).model_dump(mode="json")
    sandbox_verification = recipe_metadata.get("sandbox_verification")
    if not isinstance(sandbox_verification, dict):
        sandbox_verification = {}

    existing_failure_bundle = sandbox_run_response.get("failure_bundle")
    existing_error = ""
    if isinstance(existing_failure_bundle, dict):
        existing_error = str(existing_failure_bundle.get("error") or "")

    repair_attempts = recipe_metadata.get("repair_attempts")
    if not isinstance(repair_attempts, list):
        repair_attempts = []

    return {
        "schema_version": 1,
        "source": "hobbes_backend_repo_demo_candidate_verification",
        "status": "repair_ready",
        "recipe_id": str(getattr(recipe, "id", "")),
        "organization_id": str(getattr(recipe, "organization_id", "")),
        "candidate_id": recipe_candidate.get("id"),
        "candidate_version": recipe_candidate.get("generated_at") or recipe_candidate.get("id"),
        "repo_context": {
            "provider": getattr(recipe, "repo_provider", None),
            "repo_url": getattr(recipe, "repo_url", None),
            "repo_full_name": getattr(recipe, "repo_full_name", None),
            "branch": recipe_candidate.get("branch") or getattr(recipe, "branch", None),
            "root_dir": getattr(recipe, "root_dir", None),
            "commit_sha": recipe_candidate.get("commit_sha"),
            "repo_index_id": recipe_candidate.get("repo_index_id"),
            "index_job_id": (recipe_metadata.get("code_indexing") or {}).get("job_id")
            if isinstance(recipe_metadata.get("code_indexing"), dict)
            else None,
            "github_installation_id": getattr(recipe, "github_installation_id", None),
            "github_repository_id": getattr(recipe, "github_repository_id", None),
        },
        "candidate": {
            "status": candidate_payload.get("status"),
            "source": recipe_candidate.get("source"),
            "model": recipe_candidate.get("model"),
            "confidence": candidate_payload.get("confidence")
            if candidate_payload.get("confidence") is not None
            else recipe_candidate.get("confidence"),
            "package_manager": candidate_payload.get("package_manager"),
            "config": candidate_config_repair_snapshot(candidate_payload.get("config")),
            "env_template_keys": string_keys(candidate_payload.get("env_template")),
            "demo": candidate_payload.get("demo") if isinstance(candidate_payload.get("demo"), dict) else {},
            "warnings": candidate_payload.get("warnings") if isinstance(candidate_payload.get("warnings"), list) else [],
            "evidence": candidate_payload.get("evidence") if isinstance(candidate_payload.get("evidence"), list) else [],
            "evidence_summary": recipe_candidate.get("evidence_summary") or {},
        },
        "execution": {
            "sandbox_run_id": sandbox_run_response.get("id"),
            "run_type": sandbox_run_response.get("run_type"),
            "status": "failed" if error else sandbox_run_response.get("status"),
            "stage": sandbox_verification.get("stage")
            or (sandbox_run_response.get("metadata") or {}).get("stage"),
            "sandbox_id": sandbox_run_response.get("sandbox_id"),
            "preview_url": sandbox_run_response.get("preview_url"),
            "preview_urls": sandbox_run_response.get("preview_urls") or [],
            "launch_plan": sandbox_run_response.get("launch_plan") or sandbox_verification.get("launch_plan") or {},
            "checks": sandbox_run_response.get("checks") or [],
            "error": error or existing_error or sandbox_verification.get("error"),
            "metadata": sandbox_run_response.get("metadata") or {},
            "started_at": sandbox_run_response.get("started_at"),
            "completed_at": completed_at or sandbox_run_response.get("completed_at"),
        },
        "repair_history": repair_attempts,
        "constraints": {
            "max_repair_attempts": 3,
            "attempt_count": len(repair_attempts),
            "allowed_write_scope": "sandbox_workspace",
            "forbidden_actions": [
                "push_to_customer_repo",
                "write_to_production_services",
                "persist_raw_secrets",
            ],
            "secret_policy": "Do not include raw secrets, private keys, tokens, or customer data in repair output.",
        },
        "expected_agent_output": {
            "status": "repaired|blocked|no_change",
            "revised_candidate": "Full candidate payload when repaired.",
            "change_summary": "Short explanation of commands/env/db/port/cwd changes.",
            "commands_changed": [],
            "confidence": 0.0,
            "blockers": [],
            "evidence": [],
        },
    }


def build_candidate_metadata_from_repair(
    *,
    current_candidate: dict[str, Any],
    repaired_candidate_payload: dict[str, Any],
    repair_attempt_id: str,
    repaired_at: str,
    agent_response: dict[str, Any],
) -> dict[str, Any]:
    previous_snapshot = candidate_review_snapshot(current_candidate)
    revised_snapshot = candidate_payload_review_snapshot(repaired_candidate_payload)
    return {
        "id": str(uuid4()),
        "recipe_id": current_candidate.get("recipe_id"),
        "status": "generated",
        "generated_at": repaired_at,
        "repo_index_id": current_candidate.get("repo_index_id"),
        "repo_url": current_candidate.get("repo_url"),
        "commit_sha": current_candidate.get("commit_sha"),
        "branch": current_candidate.get("branch"),
        "source": "codebase_agent_repair",
        "model": agent_response.get("model"),
        "usage": agent_response.get("usage") or {},
        "confidence": repaired_candidate_payload.get("confidence")
        if repaired_candidate_payload.get("confidence") is not None
        else agent_response.get("confidence"),
        "candidate_status": repaired_candidate_payload.get("status"),
        "candidate": repaired_candidate_payload,
        "evidence_summary": current_candidate.get("evidence_summary") or {},
        "repair": {
            "attempt_id": repair_attempt_id,
            "previous_candidate_id": current_candidate.get("id"),
            "status": agent_response.get("status"),
            "change_summary": agent_response.get("change_summary"),
            "commands_changed": agent_response.get("commands_changed") or [],
            "blockers": agent_response.get("blockers") or [],
            "evidence": agent_response.get("evidence") or [],
            "previous_candidate_snapshot": previous_snapshot,
            "revised_candidate_snapshot": revised_snapshot,
            "repaired_at": repaired_at,
        },
    }


def validate_repaired_candidate_payload(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Codebase-agent repair did not return a revised candidate payload.",
        )
    config = value.get("config")
    if not isinstance(config, dict) or not isinstance(config.get("services"), dict) or not config["services"]:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Codebase-agent repair returned a revised candidate without config.services.",
        )
    return value
