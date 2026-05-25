"""
End-to-end integration tests for the Optimization Workflow pipeline.

Full flow covered:
  A. Resume existing awaiting_review batch via /apply (enable_ab_test=False so
     the staging prompt is NOT promoted to production — testing only).
  B. Auth regression: unauthenticated list must return 200 under EVALS_ALLOW_UNAUTH.
  C. Fresh workflow: start → poll to awaiting_review → apply → poll to terminal.
  D. Concurrency guard: second /start while one is active returns 409.
  E. Data isolation: random org gets an empty list (no leakage).

Prerequisites:
  - FastAPI server running:
      $env:EVALS_ALLOW_UNAUTH="true"
      python -m uvicorn main:app --host 0.0.0.0 --port 8000
  - Database migrations applied

Run:
  cd backend
  pytest tests/evals/test_optimization_workflow_e2e.py -v -s -m integration
"""

from __future__ import annotations

import os
import time
import uuid

import httpx
import pytest

pytestmark = pytest.mark.integration

BASE_URL = os.getenv("EVALS_E2E_BASE_URL", "http://localhost:8000")
ORG_ID   = os.getenv("EVALS_E2E_ORG_ID",  "aaca0efd-d49a-4179-887e-89d2d7853096")

PREFIX = "/api/evals/optimization-workflows"
TIMEOUT = 30

# All statuses that count as "done" and no longer block a new start
_TERMINAL_STATUSES = {
    "completed", "failed",
    "workflow_complete", "workflow_complete_no_changes",
    "workflow_complete_regression", "workflow_complete_inconclusive",
}


# ──────────────────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def http():
    with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT) as c:
        yield c


@pytest.fixture(scope="module")
def state():
    """Mutable dict shared across all tests in the module."""
    return {}


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _minimal_workflow_request() -> dict:
    """Minimal POST /start payload.

    - pause_before_apply=True  → workflow pauses at awaiting_review so we can
      test the /apply step.
    - enable_ab_test=False      → /apply will pass this through; the staging
      prompt is uploaded to Langfuse but NOT promoted to production label.
    """
    return {
        "mode": "batch_simulation",
        "auto_discover_datasets": True,
        "score_threshold": 60.0,
        "max_changes": 3,
        "pause_before_apply": True,
        "enable_ab_test": False,       # ← no staging→production promotion
        "run_custom_evaluators": False,
        "max_traces": 10,
    }


def _poll_until(
    http: httpx.Client,
    *,
    org_id: str,
    batch_id: str,
    until_statuses: set,
    timeout_seconds: int = 120,
    interval: int = 4,
) -> dict:
    """Poll GET /{org_id}/workflows/{batch_id} until status is in until_statuses."""
    deadline = time.time() + timeout_seconds
    last: dict | None = None
    while time.time() < deadline:
        r = http.get(f"{PREFIX}/{org_id}/workflows/{batch_id}")
        assert r.status_code == 200, f"Poll {batch_id} failed ({r.status_code}): {r.text}"
        last = r.json()
        print(f"  polling {batch_id[:8]}… status={last['status']}")
        if last["status"] in until_statuses:
            return last
        if last["status"] in _TERMINAL_STATUSES and last["status"] not in until_statuses:
            return last
        time.sleep(interval)
    raise AssertionError(
        f"Timed out after {timeout_seconds}s. "
        f"Waiting for {until_statuses}, last: {last}"
    )


def _non_terminal_batches(http: httpx.Client, *, org_id: str, exclude_id: str | None = None) -> list:
    r = http.get(f"{PREFIX}/{org_id}/workflows", params={"limit": 50})
    assert r.status_code == 200
    return [
        b for b in r.json()
        if b["status"] not in _TERMINAL_STATUSES
        and b["batch_id"] != exclude_id
    ]


# ──────────────────────────────────────────────────────────────────────────────
# Test suite
# ──────────────────────────────────────────────────────────────────────────────

class TestOptimizationWorkflowE2E:

    # ── 0. Health ──────────────────────────────────────────────────────────

    def test_00_health(self, http: httpx.Client, state: dict):
        r = http.get("/health")
        assert r.status_code == 200, f"Health check failed: {r.text}"
        assert r.json().get("status") == "healthy"
        print(f"\n✓ Health: {r.json()}")

    # ── 1. Auth fix: list must NOT 403 under EVALS_ALLOW_UNAUTH ───────────

    def test_01_list_workflows_no_auth_returns_200(self, http: httpx.Client, state: dict):
        """Regression: after the EVALS_ALLOW_UNAUTH fix, unauthenticated list
        must return 200, not 403."""
        r = http.get(f"{PREFIX}/{ORG_ID}/workflows")
        if r.status_code == 401:
            pytest.skip("EVALS_ALLOW_UNAUTH not set on server")
        assert r.status_code == 200, (
            f"Got {r.status_code} — _check_org_access may still be blocking "
            f"unauthenticated requests even when EVALS_ALLOW_UNAUTH=true.\n{r.text}"
        )
        items = r.json()
        assert isinstance(items, list)
        print(f"\n✓ List (no auth): {len(items)} workflows")
        state["existing_batches"] = {b["batch_id"]: b["status"] for b in items}

    # ── 2. Resume live awaiting_review batch via /apply ───────────────────

    def test_02_apply_existing_awaiting_review_batch(self, http: httpx.Client, state: dict):
        """If a batch is already in awaiting_review, apply it forward.
        enable_ab_test=False → staging prompt is NOT promoted to production."""
        existing = state.get("existing_batches", {})
        awaiting = [bid for bid, st in existing.items() if st == "awaiting_review"]
        if not awaiting:
            pytest.skip("No awaiting_review batch in DB — skipping resume test")

        batch_id = awaiting[0]
        print(f"\n  Resuming awaiting_review batch {batch_id}")

        # Fetch review artifacts to confirm a generated prompt exists
        r = http.get(f"{PREFIX}/{ORG_ID}/workflows/{batch_id}")
        assert r.status_code == 200
        batch_data = r.json()
        review = batch_data.get("review_artifacts") or {}
        generated_prompt = (review.get("updated_prompt") or "").strip()
        if not generated_prompt:
            pytest.skip(
                f"Batch {batch_id} is awaiting_review but has no generated prompt "
                "in review_artifacts — cannot apply."
            )

        print(f"  Prompt preview (first 120 chars): {generated_prompt[:120]}…")

        # Apply — no updated_prompt → server uses generated one
        apply_r = http.post(
            f"{PREFIX}/{ORG_ID}/workflows/{batch_id}/apply",
            json={"enable_ab_test": False},
        )
        assert apply_r.status_code == 200, (
            f"/apply failed ({apply_r.status_code}): {apply_r.text}"
        )
        body = apply_r.json()
        assert body["batch_id"] == batch_id
        assert body["status"] == "applying_changes"
        print(f"  ✓ /apply accepted: {body['message']}")
        state["resumed_batch_id"] = batch_id

    # ── 3. Poll resumed batch to terminal ─────────────────────────────────

    def test_03_poll_resumed_batch_to_terminal(self, http: httpx.Client, state: dict):
        """Poll the resumed batch until it reaches a terminal state."""
        batch_id = state.get("resumed_batch_id")
        if not batch_id:
            pytest.skip("No resumed batch from test_02")

        print(f"\n  Polling resumed batch {batch_id} to terminal…")
        final = _poll_until(
            http,
            org_id=ORG_ID,
            batch_id=batch_id,
            until_statuses=_TERMINAL_STATUSES,
            timeout_seconds=180,
        )
        assert final["status"] in _TERMINAL_STATUSES, (
            f"Batch did not reach terminal: {final['status']}"
        )
        print(f"\n✓ Resumed batch terminal: {final['status']}")
        if final["status"] == "failed":
            err = (final.get("error") or
                   (final.get("aggregate_metrics") or {}).get("workflow_error", ""))
            print(f"  (failure reason: {err})")

        # Safety check: A/B test must not have passed (enable_ab_test=False)
        ab = final.get("ab_test_summary")
        if ab and ab.get("result") == "passed":
            pytest.fail(
                "A/B shows 'passed' even though enable_ab_test=False was sent. "
                "The staging prompt may have been promoted to production!"
            )
        print(f"  ✓ A/B test not run (ab_test_summary={ab}) — production prompt unchanged")
        state["resumed_terminal_status"] = final["status"]

    # ── 4. Start a fresh workflow from scratch ─────────────────────────────

    def test_04_start_fresh_workflow(self, http: httpx.Client, state: dict):
        """Start a brand-new workflow. Skip if another non-terminal batch blocks."""
        blocking = _non_terminal_batches(http, org_id=ORG_ID)
        if blocking:
            # If only the resumed batch is still running, wait for it
            resumed = state.get("resumed_batch_id")
            if resumed and len(blocking) == 1 and blocking[0]["batch_id"] == resumed:
                print(f"\n  Waiting for resumed batch {resumed[:8]} before starting fresh…")
                _poll_until(
                    http,
                    org_id=ORG_ID,
                    batch_id=resumed,
                    until_statuses=_TERMINAL_STATUSES,
                    timeout_seconds=180,
                )
            else:
                statuses = [(b["batch_id"][:8], b["status"]) for b in blocking]
                pytest.skip(f"Non-terminal batch(es) blocking start: {statuses}")

        r = http.post(f"{PREFIX}/{ORG_ID}/start", json=_minimal_workflow_request())
        if r.status_code == 404:
            pytest.skip(f"No prompt/agent found for org: {r.text}")
        if r.status_code == 409:
            pytest.skip(f"Concurrency guard blocked start (409): {r.text}")

        assert r.status_code == 200, f"Expected 200, got {r.status_code}: {r.text}"
        body = r.json()
        assert "batch_id" in body
        assert body["status"] == "pending"
        state["fresh_batch_id"] = body["batch_id"]
        print(f"\n✓ Fresh workflow started: batch_id={body['batch_id']}")

    # ── 5. Poll fresh batch to awaiting_review ────────────────────────────

    def test_05_poll_fresh_to_awaiting_review(self, http: httpx.Client, state: dict):
        """Fresh workflow should pause at awaiting_review (pause_before_apply=True)."""
        batch_id = state.get("fresh_batch_id")
        if not batch_id:
            pytest.skip("No fresh batch from test_04")

        print(f"\n  Polling {batch_id[:8]} to awaiting_review…")
        result = _poll_until(
            http,
            org_id=ORG_ID,
            batch_id=batch_id,
            until_statuses={"awaiting_review"} | _TERMINAL_STATUSES,
            timeout_seconds=180,
        )
        if result["status"] in _TERMINAL_STATUSES:
            err = (result.get("error") or
                   (result.get("aggregate_metrics") or {}).get("workflow_error", ""))
            print(f"\n  Workflow terminated before pausing: {result['status']} ({err})")
            state["fresh_status"] = result["status"]
            pytest.skip("Workflow terminated before awaiting_review — apply step unreachable")

        assert result["status"] == "awaiting_review"
        review = result.get("review_artifacts") or {}
        print(f"\n✓ Batch at awaiting_review")
        print(f"  feedback_summary : {(review.get('feedback_summary') or '')[:100]}")
        print(f"  proposed changes : {len(review.get('proposed_changes') or [])}")
        print(f"  updated_prompt   : {'yes' if review.get('updated_prompt') else 'MISSING'}")
        state["fresh_status"] = "awaiting_review"
        state["fresh_review"] = review

    # ── 6. Concurrency guard: /start rejected while awaiting_review ────────

    def test_06_concurrency_guard_during_awaiting_review(self, http: httpx.Client, state: dict):
        """awaiting_review counts as non-terminal → second /start returns 409."""
        if state.get("fresh_status") != "awaiting_review":
            pytest.skip("Fresh batch not at awaiting_review")

        r = http.post(f"{PREFIX}/{ORG_ID}/start", json=_minimal_workflow_request())
        if r.status_code == 404:
            pytest.skip(f"Prompt not found: {r.text}")
        assert r.status_code == 409, (
            f"Expected 409 while awaiting_review, got {r.status_code}: {r.text}"
        )
        print(f"\n✓ Concurrency guard returned 409 (batch is awaiting_review)")

    # ── 7. Apply the fresh batch (enable_ab_test=False) ────────────────────

    def test_07_apply_fresh_batch(self, http: httpx.Client, state: dict):
        """POST /apply on the fresh batch — enable_ab_test=False → no production promotion."""
        if state.get("fresh_status") != "awaiting_review":
            pytest.skip("Fresh batch not at awaiting_review")

        batch_id = state["fresh_batch_id"]
        review   = state.get("fresh_review") or {}
        if not (review.get("updated_prompt") or "").strip():
            pytest.skip("No generated prompt in review_artifacts")

        print(f"\n  Applying fresh batch {batch_id[:8]} (enable_ab_test=False)…")
        r = http.post(
            f"{PREFIX}/{ORG_ID}/workflows/{batch_id}/apply",
            json={"enable_ab_test": False},
        )
        assert r.status_code == 200, f"/apply failed ({r.status_code}): {r.text}"
        body = r.json()
        assert body["batch_id"] == batch_id
        assert body["status"] == "applying_changes"
        print(f"  ✓ /apply accepted")
        state["fresh_status"] = "applying_changes"

    # ── 8. Double-apply rejected (idempotency guard) ────────────────────────

    def test_08_apply_rejects_non_awaiting_review(self, http: httpx.Client, state: dict):
        """Calling /apply on a batch that is already applying returns 409."""
        if state.get("fresh_status") != "applying_changes":
            pytest.skip("Fresh batch is not in applying_changes state")

        batch_id = state["fresh_batch_id"]
        r = http.post(
            f"{PREFIX}/{ORG_ID}/workflows/{batch_id}/apply",
            json={"enable_ab_test": False},
        )
        assert r.status_code == 409, (
            f"Expected 409 (double-apply guard), got {r.status_code}: {r.text}"
        )
        print(f"\n✓ Double-apply correctly rejected with 409")

    # ── 9. Poll fresh batch to terminal ───────────────────────────────────

    def test_09_poll_fresh_batch_to_terminal(self, http: httpx.Client, state: dict):
        """Poll until the fresh batch reaches a terminal state."""
        batch_id = state.get("fresh_batch_id")
        if not batch_id:
            pytest.skip("No fresh batch")
        if state.get("fresh_status") not in {"applying_changes", "awaiting_review"}:
            pytest.skip("Fresh batch not in a progressable state")

        print(f"\n  Polling {batch_id[:8]} to terminal…")
        final = _poll_until(
            http,
            org_id=ORG_ID,
            batch_id=batch_id,
            until_statuses=_TERMINAL_STATUSES,
            timeout_seconds=180,
        )
        assert final["status"] in _TERMINAL_STATUSES
        print(f"\n✓ Fresh batch terminal: {final['status']}")
        if final["status"] == "failed":
            err = (final.get("error") or
                   (final.get("aggregate_metrics") or {}).get("workflow_error", ""))
            print(f"  reason: {err}")

        ab = final.get("ab_test_summary")
        if ab and ab.get("result") == "passed":
            pytest.fail(
                "A/B test shows 'passed' with enable_ab_test=False — "
                "production prompt may have been updated!"
            )
        print(f"  ✓ Production prompt unchanged (ab_test_summary={ab})")
        state["fresh_terminal_status"] = final["status"]

    # ── 10. After terminal, new /start is unblocked ────────────────────────

    def test_10_new_start_allowed_after_terminal(self, http: httpx.Client, state: dict):
        """Once the batch is terminal, a new /start should succeed (not 409)."""
        if state.get("fresh_terminal_status") not in _TERMINAL_STATUSES:
            pytest.skip("Fresh batch did not reach terminal state")

        blocking = _non_terminal_batches(
            http, org_id=ORG_ID, exclude_id=state.get("fresh_batch_id")
        )
        if blocking:
            statuses = [(b["batch_id"][:8], b["status"]) for b in blocking]
            pytest.skip(f"Other non-terminal batches blocking: {statuses}")

        r = http.post(f"{PREFIX}/{ORG_ID}/start", json=_minimal_workflow_request())
        if r.status_code == 404:
            pytest.skip(f"Prompt not found: {r.text}")
        assert r.status_code != 409, (
            "Got 409 after terminal — terminal batch is incorrectly blocking new starts."
        )
        assert r.status_code == 200, f"Expected 200, got {r.status_code}: {r.text}"
        new_id = r.json()["batch_id"]
        print(f"\n✓ New workflow started after terminal: {new_id}")
        state["new_batch_id"] = new_id

    # ── 11. Data isolation: random org gets empty list ─────────────────────

    def test_11_unknown_org_returns_empty(self, http: httpx.Client, state: dict):
        """A random org_id must return empty list (no data leakage)."""
        fake_org = str(uuid.uuid4())
        r = http.get(f"{PREFIX}/{fake_org}/workflows")
        if r.status_code in {401, 403}:
            print(f"\n✓ Unknown org returned {r.status_code} (auth enforced)")
            return
        assert r.status_code == 200
        body = r.json()
        assert body == [], f"Data leakage — unknown org returned: {body}"
        print(f"\n✓ Unknown org returns empty list (no leakage)")

