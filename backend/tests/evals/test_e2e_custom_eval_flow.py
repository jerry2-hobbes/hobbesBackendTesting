"""
Integration E2E flow for custom evaluators + batch scoring.

This module targets a live backend instance and real database state.
It covers:
1) Create custom evaluator set with initial draft version
2) Publish the created version
3) Trigger on-demand custom-eval batch scoring
4) Poll run status until terminal
5) Verify run appears in list endpoint

Run:
  cd backend
  EVALS_E2E_BASE_URL=http://localhost:8000 \
  EVALS_E2E_ORG_ID=aaca0efd-d49a-4179-887e-89d2d7853096 \
  uv run --extra test pytest tests/evals/test_e2e_custom_eval_flow.py -m integration -q -s
"""

from __future__ import annotations

import os
import re
import time
import uuid

import httpx
import pytest

pytestmark = pytest.mark.integration

BASE_URL = os.getenv("EVALS_E2E_BASE_URL", "http://localhost:8000")
ORG_ID = os.getenv("EVALS_E2E_ORG_ID", "aaca0efd-d49a-4179-887e-89d2d7853096")
DEFAULT_TIMEOUT_SECONDS = int(os.getenv("EVALS_E2E_TIMEOUT_SECONDS", "180"))


def _poll_run_until_terminal(
    http: httpx.Client,
    *,
    org_id: str,
    run_id: str,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    deadline = time.time() + timeout_seconds
    last: dict | None = None
    while time.time() < deadline:
        resp = http.get(f"/api/evals/custom-eval-scoring/{org_id}/runs/{run_id}")
        assert resp.status_code == 200, (
            f"Failed to poll run {run_id} ({resp.status_code}): {resp.text}"
        )
        last = resp.json()
        if last["status"] in {"completed", "failed"}:
            return last
        time.sleep(2)
    raise AssertionError(
        f"Timed out waiting for run {run_id}. Last payload: {last}"
    )


def _extract_run_id_from_conflict(detail: str) -> str | None:
    match = re.search(
        r"run_id=([0-9a-fA-F-]{36})",
        detail or "",
    )
    return match.group(1) if match else None


def _trigger_with_inflight_retry(
    http: httpx.Client,
    *,
    org_id: str,
    payload: dict,
    max_attempts: int = 6,
) -> dict:
    for attempt in range(1, max_attempts + 1):
        resp = http.post(
            f"/api/evals/custom-eval-scoring/{org_id}/trigger",
            json=payload,
        )
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code != 409:
            raise AssertionError(
                f"Trigger failed ({resp.status_code}): {resp.text}"
            )

        conflict_body = resp.json()
        blocking_run_id = _extract_run_id_from_conflict(conflict_body.get("detail", ""))
        if not blocking_run_id:
            raise AssertionError(
                f"409 without run_id detail on attempt {attempt}: {conflict_body}"
            )
        _poll_run_until_terminal(http, org_id=org_id, run_id=blocking_run_id)
        time.sleep(1)

    raise AssertionError(
        f"Could not trigger scoring after {max_attempts} attempts due to in-flight runs"
    )


@pytest.fixture(scope="module")
def http() -> httpx.Client:
    with httpx.Client(base_url=BASE_URL, timeout=30) as client:
        yield client


@pytest.fixture(scope="module")
def state() -> dict:
    return {}


class TestCustomEvalE2EFlow:
    def test_server_health(self, http: httpx.Client) -> None:
        response = http.get("/health")
        assert response.status_code == 200
        assert response.json().get("status") == "healthy"

    def test_create_eval_set_with_initial_version(self, http: httpx.Client, state: dict) -> None:
        payload = {
            "organization_id": ORG_ID,
            "name": f"e2e-custom-eval-{uuid.uuid4().hex[:8]}",
            "description": "E2E custom evaluator flow validation",
            "initial_version": {
                "notes": "initial e2e draft",
                "model_name": "gemini-2.5-flash",
                "temperature": 0.0,
                "criteria": [
                    {
                        "key": "discovery_quality",
                        "name": "Discovery quality",
                        "rubric": "Score 0 to 100 based on discovery depth and relevance.",
                        "score_type": "integer_0_100",
                        "pass_threshold": 70,
                        "weight": 1.0,
                        "order_index": 0,
                        "is_required": True,
                    }
                ],
            },
        }
        response = http.post("/api/evals/custom-evaluator-sets", json=payload)
        assert response.status_code == 201, (
            f"Create set failed ({response.status_code}): {response.text}"
        )
        body = response.json()
        assert body["organization_id"] == ORG_ID
        assert body["id"]
        assert body["name"] == payload["name"]
        assert len(body["versions"]) == 1
        assert body["versions"][0]["status"] == "draft"
        assert len(body["versions"][0]["criteria"]) == 1

        state["set_id"] = body["id"]
        state["version_id"] = body["versions"][0]["id"]

    def test_publish_version(self, http: httpx.Client, state: dict) -> None:
        set_id = state["set_id"]
        version_id = state["version_id"]
        response = http.post(
            f"/api/evals/custom-evaluator-sets/{set_id}/versions/{version_id}/publish",
            json={"organization_id": ORG_ID},
        )
        assert response.status_code == 200, (
            f"Publish failed ({response.status_code}): {response.text}"
        )
        body = response.json()
        assert body["id"] == set_id
        assert body["active_version_id"] == version_id
        assert body["active_version"]["id"] == version_id
        assert body["active_version"]["status"] == "published"

    def test_trigger_batch_scoring_and_poll_terminal(
        self,
        http: httpx.Client,
        state: dict,
    ) -> None:
        set_id = state["set_id"]
        fake_trace_id = str(uuid.uuid4())
        trigger_payload = {
            "select_criteria_keys": [set_id],
            "trace_ids": [fake_trace_id],
            "max_traces": 1,
        }
        trigger_body = _trigger_with_inflight_retry(
            http,
            org_id=ORG_ID,
            payload=trigger_payload,
        )
        assert trigger_body["organization_id"] == ORG_ID
        assert trigger_body["status"] == "pending"
        run_id = str(trigger_body["run_id"])
        state["run_id"] = run_id

        terminal = _poll_run_until_terminal(http, org_id=ORG_ID, run_id=run_id)
        assert str(terminal["id"]) == run_id
        assert str(terminal["organization_id"]) == ORG_ID
        assert terminal["trigger_type"] == "on_demand"
        assert terminal["status"] in {"completed", "failed"}
        assert terminal["select_criteria_keys"] == [set_id]
        assert terminal["traces_fetched"] >= 0
        assert terminal["traces_scored"] >= 0
        assert terminal["traces_failed"] >= 0
        # Run should snapshot the currently active (published) version.
        assert state["version_id"] in (terminal.get("active_versions_used") or {})

    def test_list_runs_contains_triggered_run(self, http: httpx.Client, state: dict) -> None:
        run_id = state["run_id"]
        response = http.get(
            f"/api/evals/custom-eval-scoring/{ORG_ID}/runs",
            params={"page": 1, "limit": 50},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["total"] >= 1
        run_ids = [str(item["id"]) for item in body["runs"]]
        assert run_id in run_ids
