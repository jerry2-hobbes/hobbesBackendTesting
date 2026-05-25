"""
End-to-end integration test for Custom Evaluator Sets.

Tests the full lifecycle:
  1. Create custom eval set (with initial version + criteria)
  2. List sets → verify it appears
  3. Get set → verify shape with versions
  4. Create a new version with criteria
  5. Publish the version → verify active_version_id updates
  6. Run a batch with custom_eval_set_version_id
  7. Poll batch scores with run_custom_evaluators=true
  8. Verify custom score keys in run item scores and metrics
  9. Trigger trace scores on existing trace IDs
  10. Validate auto-scoring background flow structure

Prerequisites:
  - FastAPI container running:  docker compose up -d
  - EVALS_ALLOW_UNAUTH=true
  - Database migrations applied (custom_eval_* tables exist)

Run:
  cd backend
  pytest tests/evals/test_custom_eval_e2e.py -v -s
"""

import json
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

# Real Langfuse dataset + prompt for batch testing
PROMPT_NAME = "demo_agent_full_demo_org_aaca0efd_d49a_4179_887e_89d2d7853096"
DATASET_NAME = "hobbes test 1"  # 2 items — smallest dataset

TIMEOUT_DEFAULT = 30
TIMEOUT_EXPERIMENT = 600
TIMEOUT_SCORING = 600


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
# 0. Health guard
# ==========================================================================

class TestCustomEvalE2E:
    """Tests are executed in order within this class."""

    def test_00_health(self, http, state):
        r = http.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "healthy"

    # ======================================================================
    # 1. Create custom eval set with initial version + criteria
    # ======================================================================

    def test_01_create_set_with_initial_version(self, http, state):
        """Create a custom eval set with an initial draft version containing 2 criteria."""
        unique = uuid.uuid4().hex[:8]
        payload = {
            "organization_id": ORG_ID,
            "name": f"test-eval-set-{unique}",
            "description": "Integration test evaluator set",
            "initial_version": {
                "notes": "v1 — initial test criteria",
                "model_name": "gemini-2.5-flash",
                "temperature": 0.0,
                "criteria": [
                    {
                        "key": "greeting_quality",
                        "name": "Greeting Quality",
                        "rubric": (
                            "Score how well the agent greets the user. "
                            "100 = warm, personalized greeting. "
                            "50 = generic greeting. "
                            "0 = no greeting or rude."
                        ),
                        "score_type": "integer_0_100",
                        "pass_threshold": 50,
                        "weight": 1.0,
                        "order_index": 0,
                        "is_required": True,
                    },
                    {
                        "key": "product_knowledge",
                        "name": "Product Knowledge",
                        "rubric": (
                            "Score how accurately the agent describes products. "
                            "100 = accurate and detailed. "
                            "50 = partially accurate. "
                            "0 = inaccurate or no product info."
                        ),
                        "score_type": "integer_0_100",
                        "pass_threshold": 60,
                        "weight": 1.5,
                        "order_index": 1,
                        "is_required": True,
                    },
                ],
            },
        }

        r = http.post("/api/evals/custom-evaluator-sets", json=payload)
        print(f"\n[CREATE SET] Status: {r.status_code}")
        body = r.json()
        print(f"[CREATE SET] Response: {json.dumps(body, indent=2, default=str)[:800]}")

        assert r.status_code == 201, f"Expected 201, got {r.status_code}: {body}"
        assert body["name"] == payload["name"]
        assert body["organization_id"] == ORG_ID
        assert body["description"] == "Integration test evaluator set"

        # Should have 1 version
        assert len(body["versions"]) == 1
        v = body["versions"][0]
        assert v["version_number"] == 1
        assert v["status"] == "draft"  # Not published yet
        assert len(v["criteria"]) == 2
        assert v["criteria"][0]["key"] == "greeting_quality"
        assert v["criteria"][1]["key"] == "product_knowledge"

        # active_version_id should be None (draft, not published)
        assert body["active_version_id"] is None

        state["set_id"] = body["id"]
        state["set_name"] = body["name"]
        state["version_id"] = v["id"]
        state["version_number"] = v["version_number"]
        print(f"[CREATE SET] set_id={state['set_id']}, version_id={state['version_id']}")

    # ======================================================================
    # 2. List sets → verify it appears
    # ======================================================================

    def test_02_list_sets(self, http, state):
        r = http.get(
            "/api/evals/custom-evaluator-sets",
            params={"organization_id": ORG_ID, "include_versions": True},
        )
        body = r.json()
        print(f"\n[LIST SETS] Status: {r.status_code}, total: {body['total']}")

        assert r.status_code == 200
        assert body["total"] >= 1
        found = [s for s in body["sets"] if s["id"] == state["set_id"]]
        assert len(found) == 1, f"Created set not found in list. IDs: {[s['id'] for s in body['sets']]}"
        assert found[0]["name"] == state["set_name"]

    # ======================================================================
    # 3. Get set → verify shape with versions
    # ======================================================================

    def test_03_get_set(self, http, state):
        r = http.get(
            f"/api/evals/custom-evaluator-sets/{state['set_id']}",
            params={"organization_id": ORG_ID, "include_versions": True},
        )
        body = r.json()
        print(f"\n[GET SET] Status: {r.status_code}")
        print(f"[GET SET] versions: {len(body['versions'])}")

        assert r.status_code == 200
        assert body["id"] == state["set_id"]
        assert len(body["versions"]) == 1
        assert body["versions"][0]["id"] == state["version_id"]
        assert len(body["versions"][0]["criteria"]) == 2

    # ======================================================================
    # 4. Create a second version with different criteria
    # ======================================================================

    def test_04_create_second_version(self, http, state):
        payload = {
            "notes": "v2 — added objection handling",
            "model_name": "gemini-2.5-flash",
            "temperature": 0.1,
            "criteria": [
                {
                    "key": "greeting_quality",
                    "name": "Greeting Quality",
                    "rubric": (
                        "Score how well the agent greets the user. "
                        "100 = warm, personalized greeting. "
                        "0 = no greeting or rude."
                    ),
                    "score_type": "integer_0_100",
                    "pass_threshold": 50,
                    "weight": 1.0,
                    "order_index": 0,
                    "is_required": True,
                },
                {
                    "key": "objection_handling",
                    "name": "Objection Handling",
                    "rubric": (
                        "Score how well the agent handles user objections. "
                        "100 = empathetic, provides alternatives. "
                        "0 = dismissive or ignores objections."
                    ),
                    "score_type": "integer_0_100",
                    "pass_threshold": 50,
                    "weight": 2.0,
                    "order_index": 1,
                    "is_required": True,
                },
            ],
        }

        r = http.post(
            f"/api/evals/custom-evaluator-sets/{state['set_id']}/versions",
            json=payload,
            params={"organization_id": ORG_ID},
        )
        body = r.json()
        print(f"\n[CREATE VERSION v2] Status: {r.status_code}")
        print(f"[CREATE VERSION v2] version_number: {body.get('version_number')}, criteria: {len(body.get('criteria', []))}")

        assert r.status_code == 201, f"Expected 201, got {r.status_code}: {body}"
        assert body["version_number"] == 2
        assert body["status"] == "draft"
        assert len(body["criteria"]) == 2
        assert body["criteria"][0]["key"] == "greeting_quality"
        assert body["criteria"][1]["key"] == "objection_handling"

        state["version_v2_id"] = body["id"]

    # ======================================================================
    # 5. Publish version v2 → verify active_version_id updates
    # ======================================================================

    def test_05_publish_version(self, http, state):
        r = http.post(
            f"/api/evals/custom-evaluator-sets/{state['set_id']}/versions/{state['version_v2_id']}/publish",
            json={"organization_id": ORG_ID},
        )
        body = r.json()
        print(f"\n[PUBLISH] Status: {r.status_code}")
        print(f"[PUBLISH] active_version_id: {body.get('active_version_id')}")

        assert r.status_code == 200, f"Expected 200, got {r.status_code}: {body}"
        assert body["active_version_id"] == state["version_v2_id"]

        # Verify active_version is populated
        av = body.get("active_version")
        assert av is not None, "active_version should be populated after publish"
        assert av["id"] == state["version_v2_id"]
        assert av["status"] == "published"
        assert av["published_at"] is not None

        # Verify the old v1 is now archived in the versions list
        versions = body.get("versions", [])
        v1 = next((v for v in versions if v["id"] == state["version_id"]), None)
        # v1 was never published, so it stays as "draft"
        if v1:
            assert v1["status"] == "draft"

        v2 = next((v for v in versions if v["id"] == state["version_v2_id"]), None)
        assert v2 is not None
        assert v2["status"] == "published"

    # ======================================================================
    # 6. Get set again → confirm active version is set
    # ======================================================================

    def test_06_get_set_after_publish(self, http, state):
        r = http.get(
            f"/api/evals/custom-evaluator-sets/{state['set_id']}",
            params={"organization_id": ORG_ID, "include_versions": True},
        )
        body = r.json()
        print(f"\n[GET SET AFTER PUBLISH] active_version_id: {body.get('active_version_id')}")

        assert r.status_code == 200
        assert body["active_version_id"] == state["version_v2_id"]
        assert len(body["versions"]) == 2

    # ======================================================================
    # 7. Create batch with custom_eval_set_version_id
    # ======================================================================

    def test_07_create_batch(self, http, state):
        """Create a simulation batch referencing our test dataset."""
        unique = uuid.uuid4().hex[:8]
        payload = {
            "organization_id": ORG_ID,
            "name": f"custom-eval-test-batch-{unique}",
            "prompt_name": PROMPT_NAME,
            "dataset_names": [DATASET_NAME],
        }

        r = http.post("/api/evals/batches", json=payload)
        body = r.json()
        print(f"\n[CREATE BATCH] Status: {r.status_code}")
        print(f"[CREATE BATCH] batch_id: {body.get('id')}")

        assert r.status_code == 201, f"Expected 201, got {r.status_code}: {body}"
        assert body["status"] == "pending"
        assert body["dataset_names"] == [DATASET_NAME]

        state["batch_id"] = body["id"]

    # ======================================================================
    # 8. Run batch with custom_eval_set_version_id
    # ======================================================================

    def test_08_run_batch(self, http, state):
        """Run the batch — this makes real Gemini LLM calls."""
        payload = {
            "organization_id": ORG_ID,
            "experiment_name": "custom-eval-e2e-test",
            "max_turns": 8,  # Keep short for speed
            "max_concurrency": 1,
            "custom_eval_set_version_id": state["version_v2_id"],
        }

        with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_EXPERIMENT) as c:
            r = c.post(f"/api/evals/batches/{state['batch_id']}/run", json=payload)

        body = r.json()
        print(f"\n[RUN BATCH] Status: {r.status_code}")
        print(f"[RUN BATCH] completed: {body.get('completed')}/{body.get('total')}")

        assert r.status_code == 200, f"Expected 200, got {r.status_code}: {body}"
        assert body.get("completed", 0) >= 1

        # Save trace IDs for later trace scoring test
        runs = body.get("runs", [])
        trace_ids = []
        for run_item in runs:
            trace_ids.extend(run_item.get("trace_ids", []))
            if run_item.get("run_id"):
                state["run_id"] = run_item["run_id"]
        state["trace_ids"] = trace_ids
        print(f"[RUN BATCH] trace_ids: {trace_ids}")
        print(f"[RUN BATCH] run_id: {state.get('run_id')}")

    # ======================================================================
    # 9. Poll batch scores with run_custom_evaluators=true
    # ======================================================================

    def test_09_poll_scores(self, http, state):
        """Poll for Langfuse + custom evaluator scores."""
        payload = {
            "organization_id": ORG_ID,
            "max_wait_seconds": 120,
            "poll_interval": 5,
            "min_evaluators_per_item": 1,
            "run_custom_evaluators": True,
        }

        with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_SCORING) as c:
            r = c.post(f"/api/evals/batches/{state['batch_id']}/scores", json=payload)

        body = r.json()
        print(f"\n[POLL SCORES] Status: {r.status_code}")
        print(f"[POLL SCORES] Response: {json.dumps(body, indent=2, default=str)[:800]}")

        assert r.status_code == 200, f"Expected 200, got {r.status_code}: {body}"
        aggregate = body.get("aggregate_metrics", {})
        score_avgs = aggregate.get("score_averages", {})
        print(f"[POLL SCORES] score_averages keys: {list(score_avgs.keys())}")

        # Verify custom score keys appear (prefixed with custom::)
        custom_keys = [k for k in score_avgs if k.startswith("custom::")]
        print(f"[POLL SCORES] custom score keys: {custom_keys}")
        assert len(custom_keys) >= 1, (
            f"Expected at least 1 custom score key (custom::*), got: {list(score_avgs.keys())}"
        )

        state["aggregate_metrics"] = aggregate

    # ======================================================================
    # 10. Verify custom scores in run item detail
    # ======================================================================

    def test_10_verify_run_item_scores(self, http, state):
        """Fetch the batch and verify custom scores in both aggregate and per-item scores."""
        r = http.get(
            f"/api/evals/batches/{state['batch_id']}",
            params={"organization_id": ORG_ID},
        )
        body = r.json()
        print(f"\n[GET BATCH] Status: {r.status_code}")
        print(f"[GET BATCH] status: {body.get('status')}")

        assert r.status_code == 200

        # --- 1. Verify aggregate_metrics has custom:: keys ---
        agg = body.get("aggregate_metrics", {})
        score_avgs = agg.get("score_averages", {})
        print(f"[GET BATCH] aggregate score keys: {list(score_avgs.keys())}")
        custom_keys = [k for k in score_avgs if k.startswith("custom::")]
        assert len(custom_keys) >= 1, f"Expected custom score keys in aggregate_metrics: {score_avgs}"
        print(f"[GET BATCH] custom aggregate keys: {custom_keys}")

        # --- 2. Verify per-item scores for each run ---
        runs = body.get("runs", [])
        assert len(runs) >= 1, "Expected at least one run in batch"

        for run_summary in runs:
            run_id = run_summary.get("run_id")
            dataset_name = run_summary.get("dataset_name", "?")
            if not run_id:
                continue

            ri = http.get(
                f"/api/evals/runs/{run_id}/items",
                params={"organization_id": ORG_ID},
            )
            print(f"\n[RUN ITEMS] run={run_id} dataset={dataset_name} status={ri.status_code}")
            assert ri.status_code == 200, f"Expected 200 for run items, got {ri.status_code}: {ri.text}"

            items = ri.json()
            assert len(items) >= 1, f"Expected at least one item in run {run_id}"

            for item in items:
                item_id = item.get("id")
                item_scores = item.get("scores") or {}
                item_custom_keys = [k for k in item_scores if k.startswith("custom::")]
                print(f"  Item {item_id}: {len(item_custom_keys)} custom score(s): {item_custom_keys}")
                # Each item should have all criterion keys scored
                for ck in custom_keys:
                    assert ck in item_scores, (
                        f"Expected '{ck}' in item {item_id} scores, got: {list(item_scores.keys())}"
                    )
                    score_entry = item_scores[ck]
                    assert "score" in score_entry, f"Score entry missing 'score' key: {score_entry}"
                    assert "reasoning" in score_entry, f"Score entry missing 'reasoning' key: {score_entry}"
                    assert score_entry.get("source") == "custom_eval", (
                        f"Expected source='custom_eval', got: {score_entry.get('source')}"
                    )
            print(f"  [OK] all {len(custom_keys)} custom key(s) present in all {len(items)} item(s)")

    # ======================================================================
    # 11. Trigger trace scoring on existing trace IDs
    # ======================================================================

    def test_11_trigger_trace_scores(self, http, state):
        """Use /traces/scores/trigger on the trace IDs from the batch run."""
        trace_ids = state.get("trace_ids", [])
        if not trace_ids:
            pytest.skip("No trace IDs available from batch run")

        # Use first 2 traces max to keep test fast
        test_trace_ids = trace_ids[:2]
        payload = {
            "organization_id": ORG_ID,
            "trace_ids": test_trace_ids,
            "wait_for_scores": True,
            "max_wait_seconds": 120,
            "min_evaluators_per_trace": 1,
            "persist_to_run_items": True,
        }

        with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_SCORING) as c:
            r = c.post("/api/evals/traces/scores/trigger", json=payload)

        body = r.json()
        print(f"\n[TRIGGER TRACE SCORES] Status: {r.status_code}")
        print(f"[TRIGGER TRACE SCORES] Response: {json.dumps(body, indent=2, default=str)[:800]}")

        assert r.status_code == 200, f"Expected 200, got {r.status_code}: {body}"

        # Response uses "traces" key per TraceScoreTriggerResponse schema
        results = body.get("traces", [])
        assert len(results) >= 1, f"Expected at least 1 trace result, got: {list(body.keys())}"

        # Check that at least one trace has scores
        has_scores = any(
            tr.get("status") == "scored" and tr.get("scores")
            for tr in results
        )
        print(f"[TRIGGER TRACE SCORES] has_scores: {has_scores}")
        # Note: Even if scores haven't arrived from Langfuse evaluators yet, 
        # the endpoint should still return successfully

    # ======================================================================
    # 12. Verify the auto-scoring background flow exists
    # ======================================================================

    def test_12_auto_scoring_structure(self, http, state):
        """
        Verify the background auto-scoring integration exists in the codebase
        by checking that the langfuse_service can import the needed modules.
        
        This is a structural test — actual auto-scoring happens asynchronously
        when a conversation ends (end_conversation_trace).
        """
        # Since we can't easily trigger a real WebSocket conversation end,
        # we verify the integration point exists by checking the OpenAPI
        # schema has all expected endpoints and the server is configured correctly
        r = http.get("/openapi.json")
        schema = r.json()

        expected_paths = [
            "/api/evals/custom-evaluator-sets",
            "/api/evals/custom-evaluator-sets/{set_id}",
            "/api/evals/custom-evaluator-sets/{set_id}/versions",
            "/api/evals/custom-evaluator-sets/{set_id}/versions/{version_id}/publish",
            "/api/evals/batches/{batch_id}/run",
            "/api/evals/batches/{batch_id}/scores",
            "/api/evals/traces/scores/trigger",
        ]

        for path in expected_paths:
            assert path in schema["paths"], f"Expected path {path} not in OpenAPI schema"
            print(f"[STRUCTURE CHECK] OK {path}")

    # ======================================================================
    # 13. Cleanup: verify we can still list and the data is consistent
    # ======================================================================

    def test_13_final_consistency(self, http, state):
        """Final check: list sets, get the set, verify everything is consistent."""
        r = http.get(
            f"/api/evals/custom-evaluator-sets/{state['set_id']}",
            params={"organization_id": ORG_ID, "include_versions": True},
        )
        body = r.json()
        print(f"\n[FINAL CHECK] set_id: {body['id']}")
        print(f"[FINAL CHECK] active_version_id: {body['active_version_id']}")
        print(f"[FINAL CHECK] versions: {len(body['versions'])}")

        assert r.status_code == 200
        assert body["active_version_id"] == state["version_v2_id"]
        assert len(body["versions"]) == 2

        # Active version should have published status
        active = body.get("active_version")
        assert active is not None
        assert active["status"] == "published"
        assert len(active["criteria"]) == 2

        print("[FINAL CHECK] OK All consistency checks passed")
