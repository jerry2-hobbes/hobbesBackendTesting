"""Workflow and review metadata helpers for repo-demo recipes."""

from __future__ import annotations

from typing import Any


def string_keys(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return []
    return sorted(str(key) for key in value.keys())


def candidate_config_repair_snapshot(config: Any) -> dict[str, Any]:
    if not isinstance(config, dict):
        return {}

    services: dict[str, Any] = {}
    raw_services = config.get("services")
    if isinstance(raw_services, dict):
        for service_name, service in raw_services.items():
            if not isinstance(service, dict):
                continue
            service_snapshot = {
                key: value
                for key, value in service.items()
                if key not in {"env_vars", "env"}
            }
            service_snapshot["env_var_keys"] = sorted({
                *string_keys(service.get("env_vars")),
                *string_keys(service.get("env")),
            })
            services[str(service_name)] = service_snapshot

    snapshot = {
        key: value
        for key, value in config.items()
        if key not in {"services", "env"}
    }
    snapshot["services"] = services
    snapshot["env_var_keys"] = string_keys(config.get("env"))

    database = snapshot.get("database")
    if isinstance(database, dict):
        database_snapshot = dict(database)
        if database_snapshot.get("url"):
            database_snapshot["url_present"] = True
            database_snapshot.pop("url", None)
        snapshot["database"] = database_snapshot

    return snapshot


def candidate_payload_review_snapshot(candidate_payload: Any) -> dict[str, Any]:
    if not isinstance(candidate_payload, dict):
        candidate_payload = {}
    config = candidate_payload.get("config")
    demo = candidate_payload.get("demo") if isinstance(candidate_payload.get("demo"), dict) else {}
    warnings = candidate_payload.get("warnings")
    return {
        "package_manager": candidate_payload.get("package_manager"),
        "config": candidate_config_repair_snapshot(config),
        "env_template_keys": string_keys(candidate_payload.get("env_template")),
        "demo": {
            "login_url": demo.get("loginUrl") or demo.get("login_url"),
            "preview_path": demo.get("previewPath") or demo.get("preview_path"),
        },
        "warnings": warnings if isinstance(warnings, list) else [],
        "confidence": candidate_payload.get("confidence"),
    }


def candidate_review_snapshot(recipe_candidate: dict[str, Any]) -> dict[str, Any]:
    candidate_payload = recipe_candidate.get("candidate")
    snapshot = candidate_payload_review_snapshot(candidate_payload)
    snapshot.update(
        {
            "candidate_id": recipe_candidate.get("id"),
            "source": recipe_candidate.get("source"),
            "model": recipe_candidate.get("model"),
            "repo_index_id": recipe_candidate.get("repo_index_id"),
            "commit_sha": recipe_candidate.get("commit_sha"),
            "branch": recipe_candidate.get("branch"),
        }
    )
    if snapshot.get("confidence") is None:
        snapshot["confidence"] = recipe_candidate.get("confidence")
    return snapshot


def candidate_service_changes(
    previous_snapshot: dict[str, Any] | None,
    current_snapshot: dict[str, Any],
) -> list[dict[str, Any]]:
    previous_config = previous_snapshot.get("config") if isinstance(previous_snapshot, dict) else {}
    current_config = current_snapshot.get("config") if isinstance(current_snapshot, dict) else {}
    previous_services = previous_config.get("services") if isinstance(previous_config, dict) else {}
    current_services = current_config.get("services") if isinstance(current_config, dict) else {}
    if not isinstance(previous_services, dict):
        previous_services = {}
    if not isinstance(current_services, dict):
        current_services = {}

    changes: list[dict[str, Any]] = []
    service_names = sorted({*previous_services.keys(), *current_services.keys()})
    for service_name in service_names:
        previous_service = previous_services.get(service_name)
        current_service = current_services.get(service_name)
        if not isinstance(previous_service, dict):
            previous_service = {}
        if not isinstance(current_service, dict):
            current_service = {}
        changed_fields = {}
        for field in sorted({*previous_service.keys(), *current_service.keys()}):
            previous_value = previous_service.get(field)
            current_value = current_service.get(field)
            if previous_value != current_value:
                changed_fields[field] = {
                    "from": previous_value,
                    "to": current_value,
                }
        if changed_fields:
            changes.append(
                {
                    "service": service_name,
                    "changes": changed_fields,
                }
            )
    return changes


def candidate_key_changes(previous_keys: Any, current_keys: Any) -> dict[str, list[str]]:
    previous = set(previous_keys) if isinstance(previous_keys, list) else set()
    current = set(current_keys) if isinstance(current_keys, list) else set()
    return {
        "added": sorted(current - previous),
        "removed": sorted(previous - current),
        "unchanged": sorted(previous & current),
    }


def candidate_review_diff(recipe_candidate: dict[str, Any]) -> dict[str, Any]:
    repair = recipe_candidate.get("repair")
    if not isinstance(repair, dict):
        repair = {}

    current_snapshot = repair.get("revised_candidate_snapshot")
    if not isinstance(current_snapshot, dict):
        current_snapshot = candidate_review_snapshot(recipe_candidate)
    previous_snapshot = repair.get("previous_candidate_snapshot")
    if not isinstance(previous_snapshot, dict):
        previous_snapshot = None

    return {
        "change_summary": repair.get("change_summary"),
        "commands_changed": repair.get("commands_changed") or [],
        "service_changes": candidate_service_changes(previous_snapshot, current_snapshot),
        "env_template_key_changes": candidate_key_changes(
            previous_snapshot.get("env_template_keys") if previous_snapshot else [],
            current_snapshot.get("env_template_keys"),
        ),
        "previous": previous_snapshot,
        "current": current_snapshot,
    }


def candidate_reviews_for_metadata(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    candidate_reviews = metadata.get("candidate_reviews")
    if not isinstance(candidate_reviews, list):
        return []
    return [review for review in candidate_reviews if isinstance(review, dict)]


def latest_candidate_review(metadata: dict[str, Any], candidate_id: Any) -> dict[str, Any] | None:
    for review in reversed(candidate_reviews_for_metadata(metadata)):
        if review.get("candidate_id") == candidate_id:
            return review
    return None


def repo_demo_candidate_review_state(metadata: dict[str, Any]) -> dict[str, Any]:
    recipe_candidate = metadata.get("recipe_candidate")
    if not isinstance(recipe_candidate, dict):
        return {
            "status": "not_started",
            "required": False,
            "candidate_id": None,
            "latest_review": None,
            "candidate_diff": {},
        }

    candidate_id = recipe_candidate.get("id")
    repair = recipe_candidate.get("repair")
    is_repaired_candidate = recipe_candidate.get("source") == "codebase_agent_repair" or isinstance(repair, dict)
    latest_review = latest_candidate_review(metadata, candidate_id)
    decision = latest_review.get("decision") if latest_review else None
    status_value = decision or ("pending" if is_repaired_candidate else "not_required")
    return {
        "status": status_value,
        "required": bool(is_repaired_candidate and decision != "approved"),
        "candidate_id": candidate_id,
        "review_kind": "repaired_candidate" if is_repaired_candidate else "candidate",
        "latest_review": latest_review,
        "review_count": len(
            [
                review
                for review in candidate_reviews_for_metadata(metadata)
                if review.get("candidate_id") == candidate_id
            ]
        ),
        "candidate_diff": candidate_review_diff(recipe_candidate),
        "repair_attempt_id": repair.get("attempt_id") if isinstance(repair, dict) else None,
    }


def repo_demo_workflow_state(*, recipe_status: str | None, metadata: dict[str, Any]) -> dict[str, Any]:
    code_indexing = metadata.get("code_indexing")
    if not isinstance(code_indexing, dict):
        code_indexing = {}
    recipe_generation = metadata.get("recipe_generation")
    if not isinstance(recipe_generation, dict):
        recipe_generation = {}
    recipe_candidate = metadata.get("recipe_candidate")
    if not isinstance(recipe_candidate, dict):
        recipe_candidate = {}
    sandbox_verification = metadata.get("sandbox_verification")
    if not isinstance(sandbox_verification, dict):
        sandbox_verification = {}
    repair_loop = metadata.get("repair_loop")
    if not isinstance(repair_loop, dict):
        repair_loop = {}
    repair_attempts = metadata.get("repair_attempts")
    if not isinstance(repair_attempts, list):
        repair_attempts = []
    candidate_review = metadata.get("candidate_review")
    if not isinstance(candidate_review, dict):
        candidate_review = repo_demo_candidate_review_state(metadata)

    recipe_status_normalized = str(recipe_status or "").strip().lower()
    indexing_status = str(code_indexing.get("status") or "").strip().lower()
    generation_status = str(recipe_generation.get("status") or "").strip().lower()
    generation_stage = str(recipe_generation.get("stage") or "").strip().lower()
    verification_status = str(sandbox_verification.get("status") or "").strip().lower()
    repair_loop_status = str(repair_loop.get("status") or "").strip().lower()
    repair_loop_stage = str(repair_loop.get("stage") or "").strip().lower()
    candidate_id = recipe_candidate.get("id")
    verification_candidate_id = sandbox_verification.get("candidate_id")
    sandbox_run_id = sandbox_verification.get("sandbox_run_id")
    verification_matches_candidate = not verification_candidate_id or verification_candidate_id == candidate_id
    review_status = str(candidate_review.get("status") or "").strip().lower()
    review_required = bool(candidate_review.get("required"))
    max_repair_attempts = 3
    repair_attempt_count = len(repair_attempts)
    can_attempt_repair = bool(sandbox_run_id) and repair_attempt_count < max_repair_attempts

    phase = "draft"
    next_action = "submit_index"
    requires_review = False
    review_kind: str | None = None
    blocking_reason: str | None = None

    if recipe_status_normalized == "verified" or generation_status == "verified":
        phase = "promoted"
        next_action = "launch_verified_demo"
    elif verification_status == "passed" and verification_matches_candidate:
        phase = "verification_passed"
        next_action = "promote_candidate"
        requires_review = True
        review_kind = "verified_candidate"
    elif repair_loop_status in {"queued", "running", "verifying", "repairing"}:
        phase = "repair_loop_running"
        next_action = "wait_for_repair_loop"
    elif verification_status in {"queued", "creating", "running"}:
        phase = "verification_running"
        next_action = "wait_for_verification"
    elif repair_loop_status in {"blocked", "no_change", "max_attempts_reached", "failed"}:
        phase = "repair_loop_blocked" if repair_loop_status != "no_change" else "repair_no_change"
        next_action = "review_repair_result"
        requires_review = True
        review_kind = "repair_result"
        blocking_reason = repair_loop_status
    elif generation_status in {"candidate_repair_blocked", "candidate_repair_no_change"}:
        phase = "repair_blocked" if generation_status == "candidate_repair_blocked" else "repair_no_change"
        next_action = "review_repair_result"
        requires_review = True
        review_kind = "repair_result"
        if not can_attempt_repair:
            blocking_reason = "max_repair_attempts_reached" if sandbox_run_id else "missing_failed_sandbox_run"
    elif generation_status == "candidate_repaired_ready_for_verification" or generation_stage == "candidate_repaired":
        phase = "repaired_candidate_ready"
        if review_status in {"rejected", "needs_changes"}:
            next_action = "review_repair_result"
            blocking_reason = "repaired_candidate_not_approved"
        elif review_required:
            next_action = "review_repaired_candidate"
        else:
            next_action = "verify_repaired_candidate"
        requires_review = review_required or review_status in {"rejected", "needs_changes"}
        review_kind = "repaired_candidate"
    elif verification_status == "failed":
        phase = "verification_failed"
        next_action = "request_candidate_repair" if can_attempt_repair else "review_failed_verification"
        requires_review = True
        review_kind = "verification_failure"
        if not can_attempt_repair:
            blocking_reason = "max_repair_attempts_reached" if sandbox_run_id else "missing_failed_sandbox_run"
    elif candidate_id:
        phase = "candidate_ready"
        next_action = "verify_candidate"
    elif indexing_status == "complete" and code_indexing.get("repo_index_id"):
        phase = "index_complete"
        next_action = "generate_candidate"
    elif indexing_status in {"failed", "error"} or generation_status == "index_failed":
        phase = "index_failed"
        next_action = "retry_index"
        blocking_reason = code_indexing.get("error_code") or code_indexing.get("error_message")
    elif code_indexing.get("job_id") or indexing_status in {"queued", "running", "processing", "indexing"}:
        phase = "indexing"
        next_action = "wait_for_index"

    actions = {
        "can_submit_index": phase in {"draft", "index_failed"},
        "can_generate_candidate": phase == "index_complete",
        "can_review_candidate": bool(candidate_id),
        "can_verify_candidate": phase == "candidate_ready"
        or (phase == "repaired_candidate_ready" and not review_required and review_status != "rejected"),
        "can_request_repair": (
            phase in {"verification_failed", "repair_blocked", "repair_no_change"}
            and can_attempt_repair
            and verification_matches_candidate
        ),
        "can_promote": phase == "verification_passed",
        "can_launch": phase == "promoted",
    }

    latest_repair_attempt = repair_attempts[-1] if repair_attempts and isinstance(repair_attempts[-1], dict) else None
    return {
        "phase": phase,
        "next_action": next_action,
        "requires_review": requires_review,
        "review_kind": review_kind,
        "blocking_reason": blocking_reason,
        "actions": actions,
        "ids": {
            "indexing_job_id": code_indexing.get("job_id"),
            "repo_index_id": code_indexing.get("repo_index_id") or recipe_candidate.get("repo_index_id"),
            "candidate_id": candidate_id,
            "sandbox_run_id": sandbox_run_id,
            "latest_repair_attempt_id": latest_repair_attempt.get("id") if latest_repair_attempt else None,
        },
        "statuses": {
            "recipe": recipe_status,
            "indexing": indexing_status or None,
            "generation": generation_status or None,
            "generation_stage": generation_stage or None,
            "verification": verification_status or None,
            "repair_loop": repair_loop_status or None,
            "repair_loop_stage": repair_loop_stage or None,
            "latest_repair": latest_repair_attempt.get("status") if latest_repair_attempt else None,
        },
        "repair": {
            "attempt_count": repair_attempt_count,
            "max_attempts": max_repair_attempts,
            "remaining_attempts": max(max_repair_attempts - repair_attempt_count, 0),
            "latest_attempt": latest_repair_attempt,
        },
        "repair_loop": repair_loop or None,
        "review": {
            "status": review_status or None,
            "required": review_required,
            "latest_review_id": (
                candidate_review.get("latest_review", {}).get("id")
                if isinstance(candidate_review.get("latest_review"), dict)
                else None
            ),
        },
    }
