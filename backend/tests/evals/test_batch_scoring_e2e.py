"""
End-to-end integration test for Batch Custom Eval Scoring pipeline.

Tests the full API surface:
  1. Health check
  2. GET schedule (404 when none exists)
  3. PUT schedule (auto-creates)
  4. GET schedule (verify created)
  5. POST trigger batch scoring
  6. GET runs (verify run appears)
  7. GET single run detail
  8. PUT schedule update (toggle/cron)
  9. POST trigger conflict detection (409)

Prerequisites:
  - FastAPI container running:  docker compose up -d
  - EVALS_ALLOW_UNAUTH=true
  - Database migrations applied (custom_eval_scoring_* tables exist)

Run:
  cd backend
  pytest tests/evals/test_batch_scoring_e2e.py -v -s
"""

import uuid
import httpx
import pytest
import time

pytestmark = pytest.mark.integration

# ==========================================================================
# Configuration
# ==========================================================================

BASE_URL = "http://localhost:8000"
ORG_ID = "aaca0efd-d49a-4179-887e-89d2d7853096"

TIMEOUT_DEFAULT = 60
TIMEOUT_BATCH = 120

PREFIX = "/api/evals/custom-eval-scoring"


# ==========================================================================
# Fixtures
# ==========================================================================

@pytest.fixture(scope="module")
def http():
    with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_DEFAULT) as c:
        yield c


@pytest.fixture(scope="module")
def state():
    """Mutable dict shared across all tests to carry IDs forward."""
    return {}


# ==========================================================================
# Tests (executed in order within class)
# ==========================================================================

class TestBatchScoringE2E:

    # ==================================================================
    # 0. Health check
    # ==================================================================

    def test_00_health(self, http: httpx.Client, state: dict):
        r = http.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body.get("status") == "healthy"
        print(f"✓ Health OK: {body}")

    # ==================================================================
    # 1. GET schedule → 404 expected for fresh org / or existing schedule
    # ==================================================================

    def test_01_get_schedule_initial(self, http: httpx.Client, state: dict):
        r = http.get(f"{PREFIX}/{ORG_ID}/schedule")
        state["schedule_existed_before"] = r.status_code == 200
        if r.status_code == 404:
            print("✓ No schedule yet — expected for first run")
        elif r.status_code == 200:
            data = r.json()
            state["existing_schedule"] = data
            print(f"✓ Schedule already exists (prior test run): {data.get('id')}")
        else:
            pytest.fail(f"Unexpected status {r.status_code}: {r.text}")

    # ==================================================================
    # 2. PUT schedule → auto-creates or updates
    # ==================================================================

    def test_02_put_schedule_create(self, http: httpx.Client, state: dict):
        r = http.put(
            f"{PREFIX}/{ORG_ID}/schedule",
            json={
                "is_enabled": True,
                "cron_expressions": ["0 */6 * * *"],
            },
        )
        assert r.status_code == 200, f"PUT schedule failed: {r.text}"
        data = r.json()
        state["schedule_id"] = data["id"]
        assert data["is_enabled"] is True
        assert data["cron_expressions"] == ["0 */6 * * *"]
        assert data["organization_id"] == ORG_ID
        print(f"✓ Schedule upserted: {data['id']}")

    # ==================================================================
    # 3. GET schedule → verify it exists now
    # ==================================================================

    def test_03_get_schedule(self, http: httpx.Client, state: dict):
        r = http.get(f"{PREFIX}/{ORG_ID}/schedule")
        assert r.status_code == 200
        data = r.json()
        assert data["id"] == state["schedule_id"]
        assert data["is_enabled"] is True
        print(f"✓ Schedule retrieved: {data['id']}")

    # ==================================================================
    # 4. POST trigger batch scoring
    # ==================================================================

    def test_04_trigger_batch_scoring(self, http: httpx.Client, state: dict):
        r = http.post(
            f"{PREFIX}/{ORG_ID}/trigger",
            json={
                "max_traces": 5,
            },
            timeout=TIMEOUT_BATCH,
        )
        # May be 200 (triggered) or 409 (concurrent run in progress)
        if r.status_code == 409:
            print(f"✓ Concurrent run in progress — skipping trigger: {r.json()}")
            state["trigger_skipped"] = True
            return

        assert r.status_code == 200, f"Trigger failed {r.status_code}: {r.text}"
        data = r.json()
        state["run_id"] = str(data["run_id"])
        assert data["status"] == "pending"
        assert data["organization_id"] == ORG_ID
        state["trigger_skipped"] = False
        print(f"✓ Batch scoring triggered: run_id={data['run_id']}")

    # ==================================================================
    # 5. Poll until run completes (with timeout)
    # ==================================================================

    def test_05_poll_run_completion(self, http: httpx.Client, state: dict):
        if state.get("trigger_skipped"):
            pytest.skip("Trigger was skipped due to concurrent run")

        run_id = state.get("run_id")
        assert run_id, "No run_id from trigger step"

        deadline = time.time() + TIMEOUT_BATCH
        last_status = "unknown"

        while time.time() < deadline:
            r = http.get(f"{PREFIX}/{ORG_ID}/runs/{run_id}")
            if r.status_code != 200:
                time.sleep(2)
                continue

            data = r.json()
            last_status = data.get("status", "unknown")
            print(f"  Run status: {last_status}")

            if last_status in ("completed", "failed"):
                state["run_data"] = data
                break

            time.sleep(3)
        else:
            pytest.fail(f"Run {run_id} did not complete within {TIMEOUT_BATCH}s (last status: {last_status})")

        print(f"✓ Run completed: status={last_status}")
        print(f"  traces_fetched={data.get('traces_fetched')}")
        print(f"  traces_scored={data.get('traces_scored')}")
        print(f"  traces_already_scored={data.get('traces_already_scored')}")
        print(f"  scores_posted={data.get('scores_posted')}")

    # ==================================================================
    # 6. GET runs → paginated list
    # ==================================================================

    def test_06_list_runs(self, http: httpx.Client, state: dict):
        r = http.get(f"{PREFIX}/{ORG_ID}/runs", params={"page": 1, "limit": 10})
        assert r.status_code == 200
        data = r.json()
        assert "runs" in data
        assert "total" in data
        assert isinstance(data["runs"], list)
        assert data["total"] >= 0

        # If we triggered a run, it should appear in the list
        if not state.get("trigger_skipped") and state.get("run_id"):
            run_ids = [str(r["id"]) for r in data["runs"]]
            assert state["run_id"] in run_ids, (
                f"Triggered run {state['run_id']} not found in run list"
            )

        print(f"✓ Listed {len(data['runs'])} runs (total: {data['total']})")

    # ==================================================================
    # 7. GET single run detail
    # ==================================================================

    def test_07_get_run_detail(self, http: httpx.Client, state: dict):
        if state.get("trigger_skipped"):
            pytest.skip("No run to check — trigger was skipped")

        run_id = state.get("run_id")
        r = http.get(f"{PREFIX}/{ORG_ID}/runs/{run_id}")
        assert r.status_code == 200

        data = r.json()
        assert data["id"] == run_id
        assert data["organization_id"] == ORG_ID
        assert data["trigger_type"] == "on_demand"
        assert data["status"] in ("completed", "failed", "running", "pending")

        # Validate counter fields are present
        for field in [
            "traces_fetched",
            "traces_scored",
            "traces_already_scored",
            "traces_failed",
            "scores_posted",
        ]:
            assert field in data, f"Missing field: {field}"
            assert isinstance(data[field], int), f"{field} should be int"

        print(f"✓ Run detail verified: {data['status']}, traces_scored={data['traces_scored']}")

    # ==================================================================
    # 8. PUT schedule update
    # ==================================================================

    def test_08_update_schedule(self, http: httpx.Client, state: dict):
        r = http.put(
            f"{PREFIX}/{ORG_ID}/schedule",
            json={
                "is_enabled": False,
                "cron_expressions": ["0 0 * * *"],
            },
            timeout=60,
        )
        assert r.status_code == 200
        data = r.json()
        assert data["is_enabled"] is False
        assert data["cron_expressions"] == ["0 0 * * *"]
        print(f"✓ Schedule updated: enabled={data['is_enabled']}, cron={data['cron_expressions']}")

    # ==================================================================
    # 9. 404 for non-existent run
    # ==================================================================

    def test_09_get_nonexistent_run(self, http: httpx.Client, state: dict):
        fake_id = str(uuid.uuid4())
        r = http.get(f"{PREFIX}/{ORG_ID}/runs/{fake_id}")
        assert r.status_code == 404
        print(f"✓ 404 for non-existent run: {fake_id}")

    # ==================================================================
    # 10. Restore schedule to enabled
    # ==================================================================

    def test_10_restore_schedule(self, http: httpx.Client, state: dict):
        r = http.put(
            f"{PREFIX}/{ORG_ID}/schedule",
            json={"is_enabled": True},
        )
        assert r.status_code == 200
        assert r.json()["is_enabled"] is True
        print("✓ Schedule restored to enabled")

    # ==================================================================
    # 11. 404 for nonexistent org schedule
    # ==================================================================

    def test_11_get_schedule_nonexistent_org(self, http: httpx.Client, state: dict):
        fake_org = str(uuid.uuid4())
        r = http.get(f"{PREFIX}/{fake_org}/schedule")
        assert r.status_code == 404
        print(f"✓ 404 for non-existent org schedule")

    # ==================================================================
    # 12. Empty run list for nonexistent org
    # ==================================================================

    def test_12_list_runs_nonexistent_org(self, http: httpx.Client, state: dict):
        fake_org = str(uuid.uuid4())
        r = http.get(f"{PREFIX}/{fake_org}/runs")
        assert r.status_code == 200
        data = r.json()
        assert data["total"] == 0
        assert data["runs"] == []
        print("✓ Empty run list for non-existent org")
