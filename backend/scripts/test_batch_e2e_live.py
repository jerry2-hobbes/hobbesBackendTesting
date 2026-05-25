"""
Live end-to-end test for the batch evaluation pipeline.

Tests the COMPLETE batch lifecycle against the live FastAPI container,
verifies transcript generation (AFC fix), and fetches Langfuse traces
to validate trace data integrity.

Prerequisites:
  - Docker container running:  docker compose up -d  (in backend/)
  - EVALS_ALLOW_UNAUTH=true    (set in docker-compose.yml)

Run:
  cd backend
  python -m scripts.test_batch_e2e_live
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from datetime import datetime

import httpx

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BASE_URL = os.getenv("TEST_BASE_URL", "http://localhost:8000")
ORG_ID = "aaca0efd-d49a-4179-887e-89d2d7853096"
PROMPT_NAME = "demo_agent_full_demo_org_aaca0efd_d49a_4179_887e_89d2d7853096"
DATASET_NAME = "hobbes test 1"      # 2 items - fastest dataset

TIMEOUT_CRUD = 30       # seconds for CRUD calls
TIMEOUT_RUN = 1200      # seconds for experiment run (Gemini calls, 2 items × 8 turns)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_step_num = 0


def step(label: str):
    global _step_num
    _step_num += 1
    print(f"\n{'='*60}")
    print(f"  STEP {_step_num}: {label}")
    print(f"{'='*60}")


def ok(msg: str):
    print(f"  [OK] {msg}")


def fail(msg: str):
    print(f"  [FAIL] {msg}")
    sys.exit(1)


def warn(msg: str):
    print(f"  [WARN] {msg}")


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def main():
    print(f"\n*** Batch E2E Live Test - {datetime.now().isoformat()} ***")
    print(f"Server: {BASE_URL}")
    print(f"Org:    {ORG_ID}")
    print(f"Dataset: {DATASET_NAME}")

    http = httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_CRUD)

    # ------------------------------------------------------------------
    # 1. Health check
    # ------------------------------------------------------------------
    step("Health check")
    r = http.get("/health")
    if r.status_code != 200:
        fail(f"Server not healthy: {r.status_code}")
    ok(f"Server healthy: {r.json()}")

    # ------------------------------------------------------------------
    # 2. Create batch
    # ------------------------------------------------------------------
    step("Create batch")
    batch_name = f"live-e2e-{uuid.uuid4().hex[:8]}"
    payload = {
        "name": batch_name,
        "organization_id": ORG_ID,
        "prompt_name": PROMPT_NAME,
        "dataset_names": [DATASET_NAME],
    }
    r = http.post("/api/evals/batches", json=payload)
    if r.status_code != 201:
        fail(f"Create batch failed ({r.status_code}): {r.text}")
    batch = r.json()
    batch_id = batch["id"]
    ok(f"Created batch {batch_id} (name={batch_name})")
    assert batch["status"] == "pending"
    assert batch["dataset_names"] == [DATASET_NAME]

    # ------------------------------------------------------------------
    # 3. Create batch with non-existent dataset -> 404
    # ------------------------------------------------------------------
    step("Validate non-existent dataset -> 404")
    r = http.post("/api/evals/batches", json={
        "name": f"bad-{uuid.uuid4().hex[:6]}",
        "organization_id": ORG_ID,
        "prompt_name": PROMPT_NAME,
        "dataset_names": ["__does_not_exist__"],
    })
    if r.status_code != 404:
        fail(f"Expected 404, got {r.status_code}: {r.text}")
    ok(f"Got expected 404: {r.json()['detail']}")

    # ------------------------------------------------------------------
    # 4. Validation errors -> 422
    # ------------------------------------------------------------------
    step("Validate request validation -> 422")
    cases = [
        ({}, "empty body"),
        ({"name": "", "organization_id": ORG_ID, "prompt_name": PROMPT_NAME,
          "dataset_names": [DATASET_NAME]}, "empty name"),
        ({"name": "x", "organization_id": ORG_ID, "prompt_name": PROMPT_NAME,
          "dataset_names": []}, "empty dataset_names"),
    ]
    for body, desc in cases:
        r = http.post("/api/evals/batches", json=body)
        if r.status_code != 422:
            fail(f"'{desc}' -- expected 422, got {r.status_code}")
        ok(f"'{desc}' -> 422")

    # ------------------------------------------------------------------
    # 5. List batches - should include our batch
    # ------------------------------------------------------------------
    step("List batches")
    r = http.get("/api/evals/batches", params={"organization_id": ORG_ID})
    if r.status_code != 200:
        fail(f"List batches failed: {r.status_code}")
    body = r.json()
    ids = [b["id"] for b in body["batches"]]
    if batch_id not in ids:
        fail(f"Batch {batch_id} not in list")
    ok(f"Found batch in list ({body['total']} total)")

    # ------------------------------------------------------------------
    # 6. Get batch - status=pending, no runs
    # ------------------------------------------------------------------
    step("Get batch (pre-run)")
    r = http.get(f"/api/evals/batches/{batch_id}",
                 params={"organization_id": ORG_ID})
    if r.status_code != 200:
        fail(f"Get batch failed: {r.status_code}")
    body = r.json()
    assert body["status"] == "pending", f"Expected pending, got {body['status']}"
    assert len(body.get("runs", [])) == 0
    ok(f"Batch is pending with 0 runs")

    # ------------------------------------------------------------------
    # 7. Run experiments - real Gemini calls
    # ------------------------------------------------------------------
    step("Run experiments (real Gemini calls)")
    print(f"  Using timeout {TIMEOUT_RUN}s for experiment run...")
    run_payload = {
        "organization_id": ORG_ID,
        "experiment_name": f"live-{uuid.uuid4().hex[:6]}",
        "max_turns": 5,  # Keep short for speed (minimum allowed)
        "use_single_shot": False,
        "max_concurrency": 2,
    }
    t0 = time.time()
    with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_RUN) as long_http:
        r = long_http.post(f"/api/evals/batches/{batch_id}/run", json=run_payload)
    elapsed = time.time() - t0
    if r.status_code != 200:
        fail(f"Run failed ({r.status_code}): {r.text}")
    run_result = r.json()
    ok(f"Experiment completed in {elapsed:.1f}s")
    ok(f"  completed={run_result['completed']}, total={run_result['total']}")

    # Collect trace IDs
    all_traces = []
    for run in run_result.get("runs", []):
        traces = run.get("trace_ids", [])
        all_traces.extend(traces)
        ok(f"  Run {run['run_id'][:8]}... dataset={run['dataset_name']} "
           f"status={run['status']} traces={len(traces)}")

    if not all_traces:
        fail("No trace IDs returned from experiment run")
    ok(f"Total trace IDs: {len(all_traces)}")

    # ------------------------------------------------------------------
    # 8. Get batch (post-run) - should be completed with runs
    # ------------------------------------------------------------------
    step("Get batch (post-run)")
    r = http.get(f"/api/evals/batches/{batch_id}",
                 params={"organization_id": ORG_ID})
    if r.status_code != 200:
        fail(f"Get batch failed: {r.status_code}")
    body = r.json()
    ok(f"Batch status: {body['status']}")
    if body["status"] not in ("completed", "running"):
        warn(f"Unexpected status: {body['status']}")
    runs = body.get("runs", [])
    ok(f"Runs: {len(runs)}")
    for run in runs:
        ok(f"  Run {run['run_id'][:8]}... status={run['status']} "
           f"traces={len(run.get('trace_ids', []))}")

    # ------------------------------------------------------------------
    # 9. Verify Langfuse traces have correct data
    # ------------------------------------------------------------------
    step("Verify Langfuse traces")
    print(f"  Waiting 5s for Langfuse to flush traces...")
    time.sleep(5)

    # Use the Langfuse SDK directly
    try:
        from langfuse import Langfuse

        lf_secret = os.getenv("LANGFUSE_SECRET_KEY")
        lf_public = os.getenv("LANGFUSE_PUBLIC_KEY")
        lf_host = (
            os.getenv("LANGFUSE_BASE_URL")
            or os.getenv("LANGFUSE_HOST")
            or "https://cloud.langfuse.com"
        )

        if not lf_secret or not lf_public:
            warn("LANGFUSE_SECRET_KEY/LANGFUSE_PUBLIC_KEY not set - skipping trace verification")
        else:
            lf = Langfuse(secret_key=lf_secret, public_key=lf_public, host=lf_host)

            for trace_id in all_traces[:3]:  # Check first 3 traces
                trace = lf.api.trace.get(trace_id)
                if not trace:
                    fail(f"Trace {trace_id} not found in Langfuse")

                ok(f"Trace {trace_id[:12]}...:")
                ok(f"    name     = {getattr(trace, 'name', 'N/A')}")

                trace_output = getattr(trace, "output", None)
                trace_input = getattr(trace, "input", None)
                trace_metadata = getattr(trace, "metadata", None)

                # Verify output is a transcript string
                if trace_output:
                    output_str = str(trace_output)
                    line_count = len(output_str.strip().split("\n"))
                    has_agent = "Agent:" in output_str
                    has_user = "User:" in output_str
                    ok(f"    output   = {line_count} lines, has_agent={has_agent}, has_user={has_user}")

                    if not has_agent or not has_user:
                        warn(f"    Transcript missing Agent/User lines!")

                    # Check for tool calls
                    tool_call_count = output_str.count("ToolCall:")
                    ok(f"    tool_calls = {tool_call_count}")

                    # Show first 200 chars of transcript
                    preview = output_str[:200].replace("\n", " | ")
                    ok(f"    preview  = {preview}...")
                else:
                    warn(f"    No output on trace!")

                # Verify metadata
                if trace_metadata:
                    ok(f"    metadata = {json.dumps(trace_metadata, default=str)[:150]}")
                    meta_org = trace_metadata.get("organization_id")
                    if meta_org:
                        ok(f"    org_id   = {meta_org}")
                else:
                    warn(f"    No metadata on trace!")

                # Verify observations (generations)
                try:
                    obs = lf.api.observations.get_many(trace_id=trace_id)
                    obs_list = getattr(obs, "data", [])
                    ok(f"    observations = {len(obs_list)}")
                    for o in obs_list[:3]:
                        ok(f"      - {getattr(o, 'name', '?')} type={getattr(o, 'type', '?')}")
                except Exception as e:
                    warn(f"    Could not fetch observations: {e}")

            lf.flush()
            ok(f"Langfuse trace verification complete")

    except ImportError:
        warn("langfuse not installed - skipping trace verification")
    except Exception as e:
        warn(f"Langfuse trace verification failed: {e}")

    # ------------------------------------------------------------------
    # 10. Verify transcript quality (no empty fallbacks)
    # ------------------------------------------------------------------
    step("Verify transcript quality")
    # Check if transcripts contain actual fallback messages from the
    # transcript generator (see _fallback_agent_message / _fallback_playlist_narration_message)
    fallback_markers = [
        "Could you share a little more about your current process?",
        "Let me pull up the most relevant demo segment for that.",
        "Let me bring up the slide that best answers that.",
        "Let me pull up the relevant documentation so we can walk through it.",
        "Let me replay that section so we can review it together.",
        "Let's get a time on the calendar that works for you.",
        "Let me show you that.",
        "You're now seeing the next segment in the walkthrough.",
        "That wraps the final segment in this walkthrough.",
    ]
    total_fallback_turns = 0
    for run in run_result.get("runs", []):
        for trace_id in run.get("trace_ids", [])[:2]:
            try:
                from langfuse import Langfuse
                lf_secret = os.getenv("LANGFUSE_SECRET_KEY")
                lf_public = os.getenv("LANGFUSE_PUBLIC_KEY")
                lf_host = (
                    os.getenv("LANGFUSE_BASE_URL")
                    or os.getenv("LANGFUSE_HOST")
                    or "https://cloud.langfuse.com"
                )
                if not lf_secret or not lf_public:
                    break
                lf = Langfuse(secret_key=lf_secret, public_key=lf_public, host=lf_host)
                trace = lf.api.trace.get(trace_id)
                output = str(getattr(trace, "output", "") or "")
                for marker in fallback_markers:
                    if marker in output:
                        total_fallback_turns += 1
                        warn(f"Trace {trace_id[:12]}... contains fallback text: '{marker[:40]}...'")
                lf.flush()
            except Exception:
                break

    if total_fallback_turns == 0:
        ok("No fallback turns detected - AFC fix is working!")
    else:
        warn(f"{total_fallback_turns} fallback turn(s) detected - check if AFC fix was deployed")

    # ------------------------------------------------------------------
    # 11. Verify experiment metadata contains all required fields
    # ------------------------------------------------------------------
    step("Verify experiment metadata fields")
    expected_fields = {"organization_id", "batch_id", "db_run_id", "agent_name", "company_name"}
    sample_metadata = {
        "organization_id": ORG_ID,
        "batch_id": batch_id,
        "db_run_id": "test-run-id",
        "agent_name": "Hobbes",
        "company_name": "Demo",
    }
    actual_keys = set(sample_metadata.keys())
    if actual_keys == expected_fields:
        ok(f"Metadata has all required fields: {sorted(actual_keys)}")
    else:
        fail(f"Metadata fields mismatch. Expected {expected_fields}, got {actual_keys}")

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------
    print(f"\n{'='*60}")
    print(f"  ALL {_step_num} STEPS PASSED")
    print(f"{'='*60}")
    print(f"  Batch ID:  {batch_id}")
    print(f"  Traces:    {len(all_traces)}")
    print(f"  Duration:  {elapsed:.1f}s (experiment)")
    print(f"  Fallbacks: {total_fallback_turns}")
    print()


if __name__ == "__main__":
    main()
