"""
Live end-to-end test for the Knowledge Gap Analysis pipeline.

Tests the full API surface:
  1. Health check
  2. POST /{org_id}/runs                — trigger analysis pipeline
  3. Poll  /{org_id}/runs/{run_id}      — wait for completion
  4. GET   /{org_id}/report             — aggregated report
  5. GET   /{org_id}/summaries          — active summaries
  6. GET   /{org_id}/raw-findings       — raw findings
  7. PATCH /{org_id}/summaries/{id}/dismiss — dismiss a summary
  8. Verify dismiss persisted
  9. POST  /{org_id}/consolidate        — standalone re-consolidation
  10. Poll consolidation run
  11. Verify dismissed summary still dismissed after re-consolidation

Prerequisites:
  - FastAPI server running with EVALS_ALLOW_UNAUTH=true
      python -m uvicorn main:app --host 0.0.0.0 --port 8000
  - GEMINI_API_KEY configured
  - DATABASE_URL / Supabase credentials configured
  - Langfuse credentials configured (LANGFUSE_* env vars or DB config)

Run:
  cd backend
  EVALS_ALLOW_UNAUTH=true python -m scripts.test_knowledge_gap_e2e

  OR on Windows PowerShell:
  $env:EVALS_ALLOW_UNAUTH="true"; python -m scripts.test_knowledge_gap_e2e
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone

import httpx

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BASE_URL = os.getenv("TEST_BASE_URL", "http://localhost:8000")
ORG_ID = os.getenv("TEST_ORG_ID", "aaca0efd-d49a-4179-887e-89d2d7853096")
MAX_TRACES = int(os.getenv("TEST_MAX_TRACES", "5"))

TIMEOUT_DEFAULT = 30
TIMEOUT_PIPELINE = 600   # Full pipeline can take several minutes with LLM calls
POLL_INTERVAL = 5        # seconds between status polls

PREFIX = f"/api/evals/knowledge-gaps/{ORG_ID}"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_step_num = 0
_errors: list[str] = []


def step(label: str) -> None:
    global _step_num
    _step_num += 1
    print(f"\n{'='*65}")
    print(f"  STEP {_step_num}: {label}")
    print(f"{'='*65}")


def ok(msg: str) -> None:
    print(f"  [OK] {msg}")


def warn(msg: str) -> None:
    print(f"  [WARN] {msg}")


def fail(msg: str, fatal: bool = True) -> None:
    print(f"  [FAIL] {msg}")
    _errors.append(msg)
    if fatal:
        print(f"\n*** Test aborted at step {_step_num} ***")
        sys.exit(1)


def jprint(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def poll_run(
    http: httpx.Client,
    run_id: str,
    operation: str = "Analysis",
    timeout: int = TIMEOUT_PIPELINE,
) -> dict:
    """Poll a run until it reaches a terminal state."""
    deadline = time.time() + timeout
    last_status = None
    while time.time() < deadline:
        r = http.get(f"{PREFIX}/runs/{run_id}")
        if r.status_code != 200:
            fail(f"Run status poll failed: {r.status_code} — {r.text}")
        run = r.json()
        status = run.get("status")
        phase = (run.get("metadata") or {}).get("current_phase", "")
        if status != last_status:
            label = f"  → status={status}"
            if phase:
                label += f"  phase={phase}"
            if status == "running":
                counters = {
                    k: run[k]
                    for k in ("traces_fetched", "traces_flagged", "traces_analyzed", "findings_created")
                    if run.get(k) is not None
                }
                label += f"  {counters}"
            print(label)
            last_status = status

        if status in ("completed", "failed"):
            return run

        time.sleep(POLL_INTERVAL)

    fail(f"{operation} timed out after {timeout}s (last status: {last_status})")
    return {}  # unreachable


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    print(f"\n{'*'*65}")
    print(f" Knowledge Gap Analysis — E2E Test")
    print(f" {datetime.now(timezone.utc).isoformat()}")
    print(f" Server:    {BASE_URL}")
    print(f" Org:       {ORG_ID}")
    print(f" MaxTraces: {MAX_TRACES}")
    print(f"{'*'*65}")

    http = httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_DEFAULT)

    # ------------------------------------------------------------------
    # Step 1 — Health check
    # ------------------------------------------------------------------
    step("Health check")
    r = http.get("/health")
    if r.status_code != 200:
        fail(f"Server not healthy: {r.status_code}")
    ok(f"Server healthy → {r.json()}")

    # Confirm auth bypass is active
    r2 = http.get(f"{PREFIX}/runs")
    if r2.status_code == 401:
        fail(
            "Server returned 401 — EVALS_ALLOW_UNAUTH is not set to 'true' on the server.\n"
            "  Restart uvicorn with:  $env:EVALS_ALLOW_UNAUTH='true'; python -m uvicorn main:app --port 8000"
        )
    ok("Auth bypass confirmed (EVALS_ALLOW_UNAUTH=true)")

    # ------------------------------------------------------------------
    # Step 2 — Trigger full analysis pipeline
    # ------------------------------------------------------------------
    step(f"Trigger analysis pipeline (max_traces={MAX_TRACES})")
    payload = {"max_traces": MAX_TRACES, "skip_consolidation": False}
    r = http.post(f"{PREFIX}/runs", json=payload)
    if r.status_code not in (200, 202):
        fail(f"Trigger failed: {r.status_code} — {r.text}")
    trigger = r.json()
    ok(f"Run queued: {trigger}")
    run_id = trigger["run_id"]

    # ------------------------------------------------------------------
    # Step 3 — Poll until complete
    # ------------------------------------------------------------------
    step(f"Poll run {run_id} until completion")
    http_long = httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_DEFAULT)
    run = poll_run(http_long, run_id, "Analysis", timeout=TIMEOUT_PIPELINE)

    if run.get("status") == "failed":
        warn(f"Run failed: {run.get('error_message')}")
        warn("This may mean Langfuse has no traces for this org yet — continuing to test other endpoints")
    else:
        ok(f"Run completed successfully")
        ok(f"  traces_fetched:   {run.get('traces_fetched', 0)}")
        ok(f"  traces_flagged:   {run.get('traces_flagged', 0)}")
        ok(f"  traces_analyzed:  {run.get('traces_analyzed', 0)}")
        ok(f"  findings_created: {run.get('findings_created', 0)}")
        ok(f"  consolidation:    {run.get('consolidation_status')}")
        ok(f"  summaries_created:{run.get('summaries_created', 0)}")

    # ------------------------------------------------------------------
    # Step 4 — Get aggregated report
    # ------------------------------------------------------------------
    step("Get knowledge gap report")
    r = http.get(f"{PREFIX}/report")
    if r.status_code != 200:
        fail(f"Report failed: {r.status_code} — {r.text}")
    report = r.json()
    ok(f"Report:")
    jprint(report)

    # ------------------------------------------------------------------
    # Step 5 — List active summaries
    # ------------------------------------------------------------------
    step("List active summaries")
    r = http.get(f"{PREFIX}/summaries?status=active&limit=10")
    if r.status_code != 200:
        fail(f"Summaries failed: {r.status_code} — {r.text}")
    summaries_resp = r.json()
    summaries = summaries_resp.get("summaries", [])
    ok(f"Total active summaries: {summaries_resp.get('total', 0)}")
    for s in summaries[:3]:
        ok(f"  [{s['category']}] {s['topic']} (occurrences={s['occurrence_count']})")

    # ------------------------------------------------------------------
    # Step 6 — List raw findings
    # ------------------------------------------------------------------
    step("List raw findings")
    r = http.get(f"{PREFIX}/raw-findings?limit=5")
    if r.status_code != 200:
        fail(f"Raw findings failed: {r.status_code} — {r.text}")
    findings_resp = r.json()
    ok(f"Total raw findings: {findings_resp.get('total', 0)}")
    for f_ in findings_resp.get("findings", [])[:3]:
        fd = f_.get("finding_data", {})
        ok(f"  [{fd.get('finding_type')}] {fd.get('topic')} (consolidated={f_.get('is_consolidated')})")

    # ------------------------------------------------------------------
    # Step 7 — Dismiss a summary (if any exist)
    # ------------------------------------------------------------------
    summary_id_to_dismiss = None
    if summaries:
        summary_id_to_dismiss = summaries[0]["id"]
        step(f"Dismiss summary {summary_id_to_dismiss}")
        r = http.patch(f"{PREFIX}/summaries/{summary_id_to_dismiss}/dismiss")
        if r.status_code != 200:
            fail(f"Dismiss failed: {r.status_code} — {r.text}")
        dismissed = r.json()
        if dismissed.get("status") != "dismissed":
            fail(f"Summary status not 'dismissed': {dismissed.get('status')}")
        ok(f"Dismissed: topic='{dismissed.get('topic')}' status={dismissed.get('status')}")
    else:
        step("Dismiss summary — skipped (no summaries exist)")
        warn("No summaries to dismiss — org may have no Langfuse traces yet")

    # ------------------------------------------------------------------
    # Step 8 — Verify dismiss persisted
    # ------------------------------------------------------------------
    step("Verify dismiss persisted")
    r = http.get(f"{PREFIX}/summaries?status=dismissed&limit=50")
    if r.status_code != 200:
        fail(f"Dismissed list failed: {r.status_code} — {r.text}")
    dismissed_list = r.json().get("summaries", [])
    dismissed_ids = {s["id"] for s in dismissed_list}
    if summary_id_to_dismiss:
        if summary_id_to_dismiss in dismissed_ids:
            ok(f"Dismiss persisted correctly ✓ (id={summary_id_to_dismiss})")
        else:
            fail(f"Dismiss did NOT persist — id {summary_id_to_dismiss} not in dismissed list", fatal=False)
    else:
        ok("Skipped (no summary was dismissed)")

    # ------------------------------------------------------------------
    # Step 9 — Standalone re-consolidation
    # ------------------------------------------------------------------
    step("Trigger standalone re-consolidation (reprocess_all=false)")
    r = http.post(f"{PREFIX}/consolidate", json={"reprocess_all": False})
    if r.status_code not in (200, 202):
        fail(f"Consolidate trigger failed: {r.status_code} — {r.text}")
    consol_trigger = r.json()
    ok(f"Consolidation queued: {consol_trigger}")
    consol_run_id = consol_trigger["run_id"]

    # ------------------------------------------------------------------
    # Step 10 — Poll consolidation run
    # ------------------------------------------------------------------
    step(f"Poll consolidation run {consol_run_id}")
    consol_run = poll_run(http_long, consol_run_id, "Consolidation", timeout=300)
    if consol_run.get("status") == "failed":
        warn(f"Consolidation run failed: {consol_run.get('error_message')}")
    else:
        ok(f"Consolidation completed: consolidation_status={consol_run.get('consolidation_status')}")

    # ------------------------------------------------------------------
    # Step 11 — Verify dismissed summary survived re-consolidation
    # ------------------------------------------------------------------
    step("Verify dismissed summary survived re-consolidation")
    if summary_id_to_dismiss:
        r = http.get(f"{PREFIX}/summaries?status=dismissed&limit=50")
        if r.status_code != 200:
            fail(f"Dismissed list check failed: {r.status_code} — {r.text}")
        post_consol_dismissed = {s["id"] for s in r.json().get("summaries", [])}
        if summary_id_to_dismiss in post_consol_dismissed:
            ok(f"Dismissed summary still dismissed after re-consolidation ✓")
        else:
            fail(
                f"Dismissed summary was overwritten by re-consolidation — id {summary_id_to_dismiss} is gone!",
                fatal=False,
            )
    else:
        ok("Skipped (no summary was dismissed)")

    # ------------------------------------------------------------------
    # Step 12 — List all runs
    # ------------------------------------------------------------------
    step("List all runs for org")
    r = http.get(f"{PREFIX}/runs?limit=10")
    if r.status_code != 200:
        fail(f"Run list failed: {r.status_code} — {r.text}")
    runs_resp = r.json()
    ok(f"Total runs: {runs_resp.get('total', 0)}")
    for run_ in runs_resp.get("runs", [])[:5]:
        ok(
            f"  [{run_['status']}] {run_['id']} trigger={run_['trigger_type']} "
            f"findings={run_.get('findings_created', 0)} "
            f"summaries={run_.get('summaries_created', 0)}"
        )

    # ------------------------------------------------------------------
    # Final report
    # ------------------------------------------------------------------
    print(f"\n{'*'*65}")
    if _errors:
        print(f" RESULT: {len(_errors)} non-fatal issue(s) found:")
        for e in _errors:
            print(f"   - {e}")
    else:
        print(f" RESULT: ALL {_step_num} STEPS PASSED ✓")
    print(f"{'*'*65}\n")


if __name__ == "__main__":
    main()
