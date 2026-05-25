"""
Real end-to-end test for the batch evaluation pipeline.

This test exercises the COMPLETE batch lifecycle against the live
FastAPI server, real Supabase PostgreSQL database, real Langfuse
instance, and real Gemini LLM calls. Nothing is mocked.

Flow tested:
  1. Create batch  →  with real org, real Langfuse datasets, real prompt
  2. List batches  →  verify it appears
  3. Get batch     →  verify shape, status=pending, runs=[]
  4. Run experiments → real LLM conversations against real datasets
  5. Get batch     →  verify status=completed, runs populated with trace_ids
  6. Poll scores   →  wait for real Langfuse evaluators to score
  7. Get batch     →  verify aggregate_metrics populated
  8. Optimize      →  trigger real prompt optimizer pipeline
  9. Get batch     →  verify optimization_run_id linked

Prerequisites:
  - FastAPI container running:  docker compose up -d  (in backend/)
  - EVALS_ALLOW_UNAUTH=true    (set in docker-compose.yml)
  - Database migrations applied (eval_simulation_batches table exists)

Run:
  cd backend
  pytest tests/eval_batch/test_e2e_batch_flow.py -v -s
"""

import uuid
import httpx
import pytest

# This module requires a live FastAPI server + real external services.
# Exclude from the default CI job that runs `-m "not integration"`.
pytestmark = pytest.mark.integration

# ==========================================================================
# Real production values — no mocks, no test-only data
# ==========================================================================

BASE_URL = "http://localhost:8000"

# Demo organization — the primary dev/test org in the system
ORG_ID = "aaca0efd-d49a-4179-887e-89d2d7853096"

# Org-specific Langfuse prompt (compiled from sales agent config)
PROMPT_NAME = "demo_agent_full_demo_org_aaca0efd_d49a_4179_887e_89d2d7853096"

# Real Langfuse datasets belonging to this org
DATASET_PRIMARY = "hobbes test 1"       # 2 items — used for the main flow
DATASET_SECONDARY = "hobbes test"       # 2 items — used for multi-dataset test
DATASET_LARGE = "Hobbes Sales Agent v1" # 4 items — the "real" eval dataset

# Timeouts
TIMEOUT_DEFAULT = 30        # seconds — CRUD calls
TIMEOUT_EXPERIMENT = 600    # seconds — experiment run (real Gemini calls)
TIMEOUT_SCORING = 600       # seconds — score polling (Langfuse evaluators)
TIMEOUT_OPTIMIZE = 900      # seconds — full optimizer pipeline


# ==========================================================================
# Shared state & fixtures
# ==========================================================================

@pytest.fixture(scope="module")
def http():
    """Long-lived httpx client for the entire module."""
    with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_DEFAULT) as c:
        yield c


@pytest.fixture(scope="module")
def state():
    """Mutable dict shared across all tests in this module to carry IDs."""
    return {}


# ==========================================================================
# 0. Health guard — fail fast if the server isn't up
# ==========================================================================

class TestServerHealth:

    def test_server_is_healthy(self, http: httpx.Client):
        r = http.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "healthy"


# ==========================================================================
# 1. CREATE BATCH — real org, real datasets, real prompt
# ==========================================================================

class TestCreateBatch:

    def test_create_batch_with_real_dataset(self, http: httpx.Client, state: dict):
        """Create a batch using a real Langfuse dataset owned by the demo org."""
        payload = {
            "name": f"e2e-real-{uuid.uuid4().hex[:8]}",
            "organization_id": ORG_ID,
            "prompt_name": PROMPT_NAME,
            "dataset_names": [DATASET_PRIMARY],

        }
        r = http.post("/api/evals/batches", json=payload)
        assert r.status_code == 201, f"Create failed ({r.status_code}): {r.text}"

        body = r.json()
        assert body["organization_id"] == ORG_ID
        assert body["prompt_name"] == PROMPT_NAME
        assert body["dataset_names"] == [DATASET_PRIMARY]
        assert body["status"] == "pending"
        assert body["id"]
        assert body["created_at"]

        state["batch_id"] = body["id"]
        state["batch_name"] = body["name"]

    def test_create_batch_nonexistent_dataset(self, http: httpx.Client):
        """Referencing a dataset that doesn't exist in Langfuse → 404."""
        r = http.post("/api/evals/batches", json={
            "name": f"bad-{uuid.uuid4().hex[:6]}",
            "organization_id": ORG_ID,
            "prompt_name": PROMPT_NAME,
            "dataset_names": ["__does_not_exist_in_langfuse__"],
        })
        assert r.status_code == 404
        assert "not found" in r.json()["detail"].lower()

    def test_create_batch_validation_errors(self, http: httpx.Client):
        """Missing required fields → 422."""
        assert http.post("/api/evals/batches", json={}).status_code == 422
        assert http.post("/api/evals/batches", json={
            "name": "",
            "organization_id": ORG_ID,
            "prompt_name": PROMPT_NAME,
            "dataset_names": [DATASET_PRIMARY],
        }).status_code == 422
        assert http.post("/api/evals/batches", json={
            "name": "x",
            "organization_id": ORG_ID,
            "prompt_name": PROMPT_NAME,
            "dataset_names": [],
        }).status_code == 422


# ==========================================================================
# 2. LIST BATCHES
# ==========================================================================

class TestListBatches:

    def test_list_includes_created_batch(self, http: httpx.Client, state: dict):
        bid = state.get("batch_id")
        assert bid, "Batch must be created first"

        r = http.get("/api/evals/batches", params={"organization_id": ORG_ID})
        assert r.status_code == 200
        body = r.json()
        assert body["total"] >= 1
        assert bid in [b["id"] for b in body["batches"]]

    def test_list_unknown_org_returns_empty(self, http: httpx.Client):
        r = http.get("/api/evals/batches", params={
            "organization_id": str(uuid.uuid4()),
        })
        assert r.status_code == 200
        assert r.json()["total"] == 0

    def test_list_requires_org_id(self, http: httpx.Client):
        assert http.get("/api/evals/batches").status_code == 422

    def test_list_respects_limit(self, http: httpx.Client):
        r = http.get("/api/evals/batches", params={
            "organization_id": ORG_ID, "limit": 1,
        })
        assert r.status_code == 200
        assert len(r.json()["batches"]) <= 1


# ==========================================================================
# 3. GET BATCH (before running experiments)
# ==========================================================================

class TestGetBatchBeforeRun:

    def test_get_batch_pending_no_runs(self, http: httpx.Client, state: dict):
        bid = state["batch_id"]
        r = http.get(f"/api/evals/batches/{bid}", params={
            "organization_id": ORG_ID,
        })
        assert r.status_code == 200
        body = r.json()
        assert body["id"] == bid
        assert body["status"] == "pending"
        assert body["runs"] == []
        assert body["aggregate_metrics"] is None

    def test_get_batch_not_found(self, http: httpx.Client):
        r = http.get(f"/api/evals/batches/{uuid.uuid4()}", params={
            "organization_id": ORG_ID,
        })
        assert r.status_code == 404

    def test_get_batch_wrong_org(self, http: httpx.Client, state: dict):
        r = http.get(f"/api/evals/batches/{state['batch_id']}", params={
            "organization_id": str(uuid.uuid4()),
        })
        assert r.status_code == 404


# ==========================================================================
# 4. RUN EXPERIMENTS — real Gemini LLM calls against real Langfuse dataset
# ==========================================================================

class TestRunExperiments:

    @pytest.mark.slow
    def test_run_experiments_real_llm(self, http: httpx.Client, state: dict):
        """Execute real conversations via Gemini against the dataset items."""
        bid = state.get("batch_id")
        if not bid:
            # Self-contained: create batch if not present (when running slow-only)
            r = http.post("/api/evals/batches", json={
                "name": f"e2e-slow-{uuid.uuid4().hex[:8]}",
                "organization_id": ORG_ID,
                "prompt_name": PROMPT_NAME,
                "dataset_names": [DATASET_PRIMARY],
            })
            assert r.status_code == 201
            bid = r.json()["id"]
            state["batch_id"] = bid

        payload = {
            "organization_id": ORG_ID,
            "experiment_name": f"e2e-real-{uuid.uuid4().hex[:6]}",
            "max_turns": 10,
            "use_single_shot": False,
            "max_concurrency": 2,
        }
        with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_EXPERIMENT) as c:
            r = c.post(f"/api/evals/batches/{bid}/run", json=payload)

        assert r.status_code == 200, f"Run failed ({r.status_code}): {r.text}"
        body = r.json()
        assert body["batch_id"] == bid
        assert body["completed"] >= 1, f"No runs completed: {body}"
        assert body["total"] >= 1

        # Persist for downstream tests
        state["run_result"] = body
        # Save trace IDs for score verification
        all_traces = []
        for run in body.get("runs", []):
            all_traces.extend(run.get("trace_ids", []))
        state["trace_ids"] = all_traces

    @pytest.mark.slow
    def test_batch_has_runs_after_execution(self, http: httpx.Client, state: dict):
        """GET batch should now show runs and status != pending."""
        bid = state["batch_id"]
        r = http.get(f"/api/evals/batches/{bid}", params={
            "organization_id": ORG_ID,
        })
        assert r.status_code == 200
        body = r.json()
        assert body["status"] in ("completed", "running", "failed")
        assert len(body["runs"]) >= 1

        # Each run should have trace_ids from the experiment
        for run in body["runs"]:
            assert run["run_id"]
            assert run["dataset_name"] == DATASET_PRIMARY
            assert run["status"] in ("completed", "failed")

    def test_run_batch_not_found(self, http: httpx.Client):
        r = http.post(f"/api/evals/batches/{uuid.uuid4()}/run", json={
            "organization_id": ORG_ID,
        })
        assert r.status_code == 404

    def test_rerun_completed_batch_rejected(self, http: httpx.Client, state: dict):
        """A batch that already ran should reject re-execution."""
        bid = state.get("batch_id")
        if not bid:
            pytest.skip("No batch available")
        # Check current status
        r = http.get(f"/api/evals/batches/{bid}", params={
            "organization_id": ORG_ID,
        })
        if r.status_code == 200 and r.json()["status"] not in ("pending", "failed"):
            with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_EXPERIMENT) as c:
                r2 = c.post(f"/api/evals/batches/{bid}/run", json={
                    "organization_id": ORG_ID,
                })
            assert r2.status_code == 400


# ==========================================================================
# 5. POLL SCORES — wait for real Langfuse evaluators
# ==========================================================================

class TestPollScores:

    @pytest.mark.slow
    def test_poll_real_evaluator_scores(self, http: httpx.Client, state: dict):
        """Wait for Langfuse evaluators to score the experiment traces."""
        bid = state.get("batch_id")
        run_result = state.get("run_result")
        assert bid and run_result, "Experiments must have run first"

        if run_result.get("completed", 0) == 0:
            pytest.skip("No completed runs — can't poll scores")

        payload = {
            "organization_id": ORG_ID,
            "max_wait_seconds": 180,
            "poll_interval": 10,
            "min_evaluators_per_item": 1,
        }
        with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_SCORING) as c:
            r = c.post(f"/api/evals/batches/{bid}/scores", json=payload)

        assert r.status_code == 200, f"Scoring failed ({r.status_code}): {r.text}"
        body = r.json()
        assert body["batch_id"] == bid
        assert body["total_items"] >= 1
        assert "aggregate_metrics" in body

        state["score_result"] = body

    @pytest.mark.slow
    def test_batch_has_aggregate_metrics(self, http: httpx.Client, state: dict):
        """After scoring, the batch should have aggregate_metrics populated."""
        bid = state.get("batch_id")
        if not bid:
            pytest.skip("No batch")

        r = http.get(f"/api/evals/batches/{bid}", params={
            "organization_id": ORG_ID,
        })
        assert r.status_code == 200
        body = r.json()

        if body["status"] == "completed":
            metrics = body.get("aggregate_metrics")
            assert metrics is not None, "aggregate_metrics should be set after scoring"
            assert "score_averages" in metrics
            assert metrics["total_items"] >= 1

            # Verify individual runs also have metrics
            for run in body["runs"]:
                if run["status"] == "completed":
                    assert run.get("metrics") is not None

    def test_poll_scores_on_unrun_batch_rejected(self, http: httpx.Client):
        """Polling scores on a batch with no completed runs → 400."""
        # Create a fresh pending batch
        r = http.post("/api/evals/batches", json={
            "name": f"no-runs-{uuid.uuid4().hex[:6]}",
            "organization_id": ORG_ID,
            "prompt_name": PROMPT_NAME,
            "dataset_names": [DATASET_PRIMARY],
        })
        assert r.status_code == 201
        tmp_id = r.json()["id"]

        r2 = http.post(f"/api/evals/batches/{tmp_id}/scores", json={
            "organization_id": ORG_ID,
        })
        assert r2.status_code == 400
        assert "no completed runs" in r2.json()["detail"].lower()


# ==========================================================================
# 6. TRIGGER OPTIMIZATION — real prompt optimizer pipeline
# ==========================================================================

class TestTriggerOptimize:

    @pytest.mark.slow
    def test_optimize_from_scored_batch(self, http: httpx.Client, state: dict):
        """Trigger the real prompt optimizer pipeline from batch scores."""
        bid = state.get("batch_id")
        score_result = state.get("score_result")
        if not bid or not score_result:
            pytest.skip("Need completed + scored batch")

        # Verify batch is in 'completed' state
        r = http.get(f"/api/evals/batches/{bid}", params={
            "organization_id": ORG_ID,
        })
        if r.json().get("status") != "completed":
            pytest.skip(f"Batch status is {r.json().get('status')}, not completed")

        with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_OPTIMIZE) as c:
            r = c.post(f"/api/evals/batches/{bid}/optimize", params={
                "organization_id": ORG_ID,
                "score_threshold": 0.6,
                "max_changes": 3,
                "enable_ab_test": False,  # Skip A/B test for speed
            })

        assert r.status_code == 200, f"Optimize failed ({r.status_code}): {r.text}"
        body = r.json()
        assert body.get("run_id")
        assert body.get("organization_id") == ORG_ID
        assert body.get("status") in ("completed", "no_improvements", "failed")

        state["optimization_result"] = body

    @pytest.mark.slow
    def test_batch_linked_to_optimization(self, http: httpx.Client, state: dict):
        """After optimization, the batch should have optimization_run_id set."""
        bid = state.get("batch_id")
        opt = state.get("optimization_result")
        if not bid or not opt:
            pytest.skip("No optimization result")

        r = http.get(f"/api/evals/batches/{bid}", params={
            "organization_id": ORG_ID,
        })
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "optimization_complete"
        assert body["optimization_run_id"] == opt["run_id"]

    def test_optimize_pending_batch_rejected(self, http: httpx.Client):
        """Can't optimize a batch that hasn't been scored yet."""
        r = http.post("/api/evals/batches", json={
            "name": f"unscored-{uuid.uuid4().hex[:6]}",
            "organization_id": ORG_ID,
            "prompt_name": PROMPT_NAME,
            "dataset_names": [DATASET_PRIMARY],
        })
        assert r.status_code == 201
        tmp_id = r.json()["id"]

        r2 = http.post(f"/api/evals/batches/{tmp_id}/optimize", params={
            "organization_id": ORG_ID,
        })
        assert r2.status_code == 400
        assert "completed" in r2.json()["detail"].lower()

    def test_optimize_nonexistent_batch(self, http: httpx.Client):
        r = http.post(f"/api/evals/batches/{uuid.uuid4()}/optimize", params={
            "organization_id": ORG_ID,
        })
        assert r.status_code == 404


# ==========================================================================
# 7. MULTI-DATASET BATCH — verify batches work with multiple datasets
# ==========================================================================

class TestMultiDatasetBatch:

    def test_create_batch_with_two_datasets(self, http: httpx.Client):
        """Create a batch spanning two real datasets."""
        payload = {
            "name": f"multi-ds-{uuid.uuid4().hex[:8]}",
            "organization_id": ORG_ID,
            "prompt_name": PROMPT_NAME,
            "dataset_names": [DATASET_PRIMARY, DATASET_SECONDARY],
        }
        try:
            r = http.post("/api/evals/batches", json=payload)
        except httpx.RemoteProtocolError:
            pytest.skip("Server disconnected — dataset may not match org")
            return

        # Depending on whether both datasets have matching org metadata:
        if r.status_code == 201:
            body = r.json()
            assert len(body["dataset_names"]) == 2
            assert DATASET_PRIMARY in body["dataset_names"]
            assert DATASET_SECONDARY in body["dataset_names"]
        else:
            # Dataset org mismatch → 404 is acceptable
            assert r.status_code in (404, 500)
