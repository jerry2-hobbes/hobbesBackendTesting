"""
Integration test for real trace-id based custom-eval scoring.

This test is opt-in and runs only when all required env vars are provided.

Required env:
  EVALS_E2E_BASE_URL
  EVALS_E2E_ORG_ID
  EVALS_E2E_PUBLISHED_SET_ID
  EVALS_E2E_REAL_TRACE_IDS  (comma-separated)
"""

from __future__ import annotations

import os
import re
import time

import httpx
import pytest

pytestmark = pytest.mark.integration

BASE_URL = os.getenv("EVALS_E2E_BASE_URL", "http://localhost:8000")
ORG_ID = os.getenv("EVALS_E2E_ORG_ID", "")
PUBLISHED_SET_ID = os.getenv("EVALS_E2E_PUBLISHED_SET_ID", "")
REAL_TRACE_IDS = [t.strip() for t in os.getenv("EVALS_E2E_REAL_TRACE_IDS", "").split(",") if t.strip()]
TIMEOUT_SECONDS = int(os.getenv("EVALS_E2E_TIMEOUT_SECONDS", "240"))

_REQUIRED_ENV_READY = bool(ORG_ID and PUBLISHED_SET_ID and REAL_TRACE_IDS)


def _extract_run_id_from_conflict(detail: str) -> str | None:
    match = re.search(r"run_id=([0-9a-fA-F-]{36})", detail or "")
    return match.group(1) if match else None


def _poll_run_until_terminal(
    http: httpx.Client,
    *,
    org_id: str,
    run_id: str,
    timeout_seconds: int = TIMEOUT_SECONDS,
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
    raise AssertionError(f"Timed out waiting for run {run_id}. Last payload: {last}")


def _trigger_with_inflight_retry(
    http: httpx.Client,
    *,
    org_id: str,
    payload: dict,
    max_attempts: int = 8,
) -> dict:
    for _ in range(max_attempts):
        resp = http.post(f"/api/evals/custom-eval-scoring/{org_id}/trigger", json=payload)
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code != 409:
            raise AssertionError(f"Trigger failed ({resp.status_code}): {resp.text}")
        body = resp.json()
        blocking_run_id = _extract_run_id_from_conflict(body.get("detail", ""))
        if not blocking_run_id:
            raise AssertionError(f"409 without run_id detail: {body}")
        _poll_run_until_terminal(http, org_id=org_id, run_id=blocking_run_id)
        time.sleep(1)
    raise AssertionError("Could not trigger scoring due to persistent in-flight runs")


@pytest.fixture(scope="module")
def http() -> httpx.Client:
    with httpx.Client(base_url=BASE_URL, timeout=30) as client:
        yield client


@pytest.mark.skipif(
    not _REQUIRED_ENV_READY,
    reason=(
        "Requires EVALS_E2E_ORG_ID, EVALS_E2E_PUBLISHED_SET_ID, "
        "and EVALS_E2E_REAL_TRACE_IDS."
    ),
)
def test_real_trace_id_trigger_fetches_non_zero_traces(http: httpx.Client) -> None:
    payload = {
        "select_criteria_keys": [PUBLISHED_SET_ID],
        "trace_ids": REAL_TRACE_IDS[:10],
        "max_traces": min(len(REAL_TRACE_IDS), 10),
    }
    trigger = _trigger_with_inflight_retry(http, org_id=ORG_ID, payload=payload)
    run_id = str(trigger["run_id"])

    terminal = _poll_run_until_terminal(http, org_id=ORG_ID, run_id=run_id)

    assert terminal["status"] == "completed", terminal
    assert terminal["select_criteria_keys"] == [PUBLISHED_SET_ID]
    assert terminal["traces_fetched"] > 0, terminal
    assert terminal["traces_fetched"] <= len(payload["trace_ids"])
    assert terminal["scores_posted"] >= 0
