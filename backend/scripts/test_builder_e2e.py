"""
Live integration test for the EvaluatorBuilderAgent API endpoints.

Tests the FULL flow with REAL database writes:
  1. Health check
  2. POST /generate-criteria           – preview only, no DB write
  3. POST /generate-and-create         – LLM generation + DB writes (set + draft version + criterion)
  4. GET  /{set_id}                    – verify DB state after create
  5. POST /{set_id}/versions           – add a manually authored version
  6. POST /{set_id}/versions/{id}/publish – publish, verify active_version_id
  7. GET  / (list)                     – verify set appears in list
  8. Update existing criterion rubric  – create a new version overriding the generated rubric
  9. Final consistency check

Prerequisites:
  - FastAPI server running:  docker compose up -d  OR  uvicorn main:app --port 8000
  - EVALS_ALLOW_UNAUTH=true in the running server's environment
  - GEMINI_API_KEY configured on the server side
  - Database migrations applied (custom_eval_* tables exist)

Run (from backend/ directory):
  python -m scripts.test_builder_e2e

  OR with pytest (needs server running):
  pytest scripts/test_builder_e2e.py -v -s
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path

import httpx

# ---------------------------------------------------------------------------
BASE_URL = os.getenv("HOBBES_BASE_URL", "http://localhost:8000")
ORG_ID   = os.getenv("HOBBES_ORG_ID",  "aaca0efd-d49a-4179-887e-89d2d7853096")
TIMEOUT  = int(os.getenv("HOBBES_TIMEOUT", "90"))
# ---------------------------------------------------------------------------

BASE = "/api/evals/custom-evaluator-sets"

# ============================================================
# Helpers
# ============================================================

def _h(title: str) -> None:
    print(f"\n{'='*64}")
    print(f"  {title}")
    print(f"{'='*64}\n")


def _ok(label: str, detail: str = "") -> None:
    msg = f"  [PASS] {label}"
    if detail:
        msg += f"  —  {detail}"
    print(msg)


def _fail(label: str, detail: str = "") -> None:
    msg = f"  [FAIL] {label}"
    if detail:
        msg += f"  —  {detail}"
    print(msg)


def _assert(condition: bool, label: str, detail: str = "") -> None:
    if condition:
        _ok(label, detail)
    else:
        _fail(label, detail)
        raise AssertionError(f"{label}: {detail}")


def _dump(body: dict | list, max_chars: int = 600) -> None:
    text = json.dumps(body, indent=2, default=str)
    if len(text) > max_chars:
        text = text[:max_chars] + "\n  ... (truncated)"
    for line in text.splitlines():
        print(f"    {line}")


# ============================================================
# Test functions
# ============================================================

def test_00_health(http: httpx.Client) -> None:
    _h("0. Health check")
    r = http.get("/health")
    body = r.json()
    _assert(r.status_code == 200, "HTTP 200", str(r.status_code))
    _assert(body.get("status") == "healthy", "status=healthy", str(body))
    print(f"  Server: {BASE_URL}")


def test_01_generate_criteria_preview(http: httpx.Client) -> dict:
    """POST /generate-criteria — preview only, no DB write."""
    _h("1. Generate criteria preview (no DB write)")

    payload = {
        "description": (
            "Evaluate how well the sales agent handles objections from the prospect. "
            "The agent should acknowledge the concern, address it with specific evidence "
            "or data, and smoothly transition back to the demo flow without being dismissive."
        ),
        "name_hint": "Objection Handling",
    }

    print(f"  Calling POST {BASE}/generate-criteria ...")
    print(f"  Description: {payload['description'][:80]}...")
    t0 = time.time()
    r = http.post(f"{BASE}/generate-criteria", json=payload)
    elapsed = round(time.time() - t0, 1)
    body = r.json()

    _assert(r.status_code == 200, f"HTTP 200 ({elapsed}s)", str(r.status_code))
    _assert(bool(body.get("suggested_name")), "suggested_name populated",       body.get("suggested_name", ""))
    _assert(bool(body.get("suggested_slug")), "suggested_slug populated",       body.get("suggested_slug", ""))
    _assert(bool(body.get("suggested_description")), "suggested_description populated")
    _assert(bool(body.get("rubric")) and len(body["rubric"]) > 200, "rubric non-empty",  f"{len(body.get('rubric', ''))} chars")
    _assert("{{transcript}}" in body["rubric"],  "rubric has {{transcript}} placeholder")
    _assert("OBJECTIVE" in body["rubric"] or "TASK" in body["rubric"], "rubric has OBJECTIVE/TASK section")
    _assert("SCORING" in body["rubric"].upper(), "rubric has SCORING section")
    _assert("0" in body["rubric"] and "100" in body["rubric"], "rubric uses 0-100 scale")
    _assert("OUTPUT INSTRUCTIONS" in body["rubric"], "rubric has OUTPUT INSTRUCTIONS block")
    if isinstance(body.get("key_checkpoints"), list) and len(body["key_checkpoints"]) >= 3:
        _ok(f"key_checkpoints count = {len(body['key_checkpoints'])}")
    else:
        print(f"  [WARN] key_checkpoints missing or < 3 (non-critical): {body.get('key_checkpoints', [])}")

    print(f"\n  suggested_name        : {body['suggested_name']}")
    print(f"  suggested_slug        : {body['suggested_slug']}")
    print(f"  suggested_description : {body['suggested_description'][:80]}...")
    print(f"  rubric length         : {len(body['rubric'])} chars")
    print(f"  key_checkpoints       : {body['key_checkpoints']}")

    return body


def test_02_generate_and_create(http: httpx.Client, state: dict) -> None:
    """POST /generate-and-create — LLM generation + DB write (set + draft version + 1 criterion)."""
    _h("2. Generate and create eval set (DB write)")

    unique = uuid.uuid4().hex[:6]
    payload = {
        "organization_id": ORG_ID,
        "description": (
            "Evaluate how effectively the agent performs sales discovery "
            "before transitioning into the demo. "
            "Asking one or two high-quality questions is ideal. "
            "Too many questions or no questions at all should be penalized."
        ),
        "name": f"builder-test-{unique}",
    }

    print(f"  Calling POST {BASE}/generate-and-create ...")
    print(f"  Description: {payload['description'][:80]}...")
    t0 = time.time()
    r = http.post(f"{BASE}/generate-and-create", json=payload)
    elapsed = round(time.time() - t0, 1)
    body = r.json()

    print(f"\n  Response ({r.status_code}, {elapsed}s):")
    _dump(body)

    _assert(r.status_code == 201, f"HTTP 201 ({elapsed}s)", str(r.status_code))

    # ---- Set-level checks ----
    _assert(body.get("id"),                          "set.id populated")
    _assert(body["organization_id"] == ORG_ID,       "set.organization_id matches")
    _assert(body["name"] == payload["name"],          "set.name matches request")
    _assert(bool(body.get("description")),           "set.description populated (from LLM)")
    _assert(body.get("active_version_id") is None,   "active_version_id=None (draft not published yet)")

    # ---- Version checks ----
    versions = body.get("versions", [])
    _assert(len(versions) == 1,                      "exactly 1 version", f"got {len(versions)}")
    v = versions[0]
    _assert(v["version_number"] == 1,                "version_number=1")
    _assert(v["status"] == "draft",                  "status=draft (not Published)")

    # ---- Criterion checks ----
    criteria = v.get("criteria", [])
    _assert(len(criteria) == 1,                                      "exactly 1 criterion (LLM-generated)")
    c = criteria[0]
    _assert(bool(c.get("key")),                                      "criterion.key populated",  c.get("key", ""))
    _assert(bool(c.get("name")),                                     "criterion.name populated", c.get("name", ""))
    _assert("{{transcript}}" in (c.get("rubric") or ""),             "criterion.rubric has {{transcript}}")
    _assert(c.get("score_type") == "integer_0_100",                  "criterion.score_type=integer_0_100")
    _assert(c.get("weight") == 1.0,                                  "criterion.weight=1.0")
    _assert(c.get("is_required") is True,                            "criterion.is_required=True")
    # FastAPI serialises with alias by default, so the key is "extra_metadata"
    meta = c.get("extra_metadata") or c.get("metadata") or {}
    _assert(meta.get("generated_by") == "evaluator_builder_agent",  "metadata.generated_by=evaluator_builder_agent", str(meta))

    print(f"\n  set_id      : {body['id']}")
    print(f"  version_id  : {v['id']}")
    print(f"  criterion   : key={c['key']}  name={c['name']}")
    print(f"  rubric      : {len(c.get('rubric',''))} chars — first 80: {(c.get('rubric') or '')[:80]}...")
    print(f"  checkpoints : {meta.get('key_checkpoints', [])}")

    state["set_id"]         = body["id"]
    state["set_name"]       = body["name"]
    state["version_id"]     = v["id"]
    state["criterion_key"]  = c["key"]
    state["criterion_rubric"] = c.get("rubric", "")


def test_03_get_set_after_create(http: httpx.Client, state: dict) -> None:
    """GET /{set_id} — verify DB state matches what was written."""
    _h("3. GET set after create — verify DB state")

    r = http.get(f"{BASE}/{state['set_id']}", params={"organization_id": ORG_ID, "include_versions": True})
    body = r.json()

    _assert(r.status_code == 200, "HTTP 200")
    _assert(body["id"] == state["set_id"], "id matches")
    _assert(body["name"] == state["set_name"], "name matches")
    versions = body.get("versions", [])
    _assert(len(versions) == 1, "1 version in DB", f"got {len(versions)}")
    v = versions[0]
    _assert(v["id"] == state["version_id"], "version id matches")
    criteria = v.get("criteria", [])
    _assert(len(criteria) == 1, "1 criterion in DB")
    _assert(criteria[0]["key"] == state["criterion_key"], "criterion key matches", state["criterion_key"])
    _assert("{{transcript}}" in (criteria[0].get("rubric") or ""), "rubric has {{transcript}} in DB")

    _ok("DB state is consistent after generate-and-create")


def test_04_add_manual_version(http: httpx.Client, state: dict) -> None:
    """POST /{set_id}/versions — add a manually authored version alongside the generated one."""
    _h("4. Add a manually authored version")

    payload = {
        "notes": "Manual override — simplified rubric for v2",
        "model_name": "gemini-2.5-flash",
        "temperature": 0.0,
        "criteria": [
            {
                "key": state["criterion_key"],
                "name": "Discovery Quality",
                "rubric": (
                    "OBJECTIVE\n"
                    "Evaluate whether the Agent asked at least one focused discovery question before demoing.\n\n"
                    "Conversation Transcript (alternating Agent/User):\n"
                    "{{transcript}}\n\n"
                    "SCORING GUIDELINES (0\u201390-100)\n"
                    "90-100: One or two high-quality questions asked, minimal pitching during discovery.\n"
                    "70-89: Question asked but slightly generic or poorly timed.\n"
                    "40-69: Rushed discovery, mixed with premature pitching.\n"
                    "0-39: No discovery question asked at all.\n\n"
                    "OUTPUT INSTRUCTIONS\n"
                    "Output exactly TWO lines and nothing else:\n\n"
                    "Line 1: Score: <integer between 0 and 100>\n"
                    "Line 2: Reason: <one clear sentence explaining why this score was assigned>"
                ),
                "score_type": "integer_0_100",
                "weight": 1.0,
                "order_index": 0,
                "is_required": True,
            },
        ],
    }

    r = http.post(f"{BASE}/{state['set_id']}/versions", json=payload, params={"organization_id": ORG_ID})
    body = r.json()

    _assert(r.status_code == 201, "HTTP 201", str(r.status_code))
    _assert(body["version_number"] == 2, "version_number=2")
    _assert(body["status"] == "draft", "status=draft")
    criteria = body.get("criteria", [])
    _assert(len(criteria) == 1, "1 criterion")
    _assert("{{transcript}}" in criteria[0]["rubric"], "manual rubric has {{transcript}}")
    _assert(criteria[0]["score_type"] == "integer_0_100", "score_type=integer_0_100")

    state["version_v2_id"] = body["id"]
    _ok("Manual v2 created", f"version_id={body['id']}, version_number={body['version_number']}")


def test_05_publish_version(http: httpx.Client, state: dict) -> None:
    """POST /{set_id}/versions/{id}/publish — activate the manual version."""
    _h("5. Publish version v2")

    r = http.post(
        f"{BASE}/{state['set_id']}/versions/{state['version_v2_id']}/publish",
        json={"organization_id": ORG_ID},
    )
    body = r.json()

    _assert(r.status_code == 200, "HTTP 200", str(r.status_code))
    _assert(body["active_version_id"] == state["version_v2_id"], "active_version_id updated")

    av = body.get("active_version")
    _assert(av is not None, "active_version populated in response")
    _assert(av["status"] == "published", "active_version.status=published")
    _assert(av["published_at"] is not None, "published_at set")
    _assert(len(av.get("criteria", [])) == 1, "active_version has 1 criterion")

    # v1 was never published → stays draft
    versions = body.get("versions", [])
    v1 = next((v for v in versions if v["id"] == state["version_id"]), None)
    if v1:
        _assert(v1["status"] == "draft", "v1 stays draft (was never published)")

    _ok("Version published", f"active_version_id={body['active_version_id']}")


def test_06_list_sets(http: httpx.Client, state: dict) -> None:
    """GET / — verify our set appears in the list."""
    _h("6. List sets — verify set is in list")

    r = http.get(BASE, params={"organization_id": ORG_ID, "include_versions": False})
    body = r.json()

    _assert(r.status_code == 200, "HTTP 200")
    _assert(body["total"] >= 1, "total >= 1", str(body["total"]))
    found = [s for s in body["sets"] if s["id"] == state["set_id"]]
    _assert(len(found) == 1, "set appears exactly once in list")
    _assert(found[0]["active_version_id"] == state["version_v2_id"], "active_version_id = v2")
    _ok("Set found in list", f"total={body['total']}")


def test_07_openapi_new_endpoints(http: httpx.Client) -> None:
    """Check OpenAPI schema includes the two new builder endpoints."""
    _h("7. Verify new endpoints in OpenAPI schema")

    r = http.get("/openapi.json")
    schema = r.json()
    paths = schema.get("paths", {})

    expected = [
        f"{BASE}/generate-criteria",
        f"{BASE}/generate-and-create",
    ]
    for path in expected:
        _assert(path in paths, f"path exists in schema: {path}")


def test_08_final_consistency(http: httpx.Client, state: dict) -> None:
    """Final read-back — confirm entire DB state is coherent."""
    _h("8. Final consistency read-back")

    r = http.get(f"{BASE}/{state['set_id']}", params={"organization_id": ORG_ID, "include_versions": True})
    body = r.json()

    _assert(r.status_code == 200, "HTTP 200")
    _assert(body["active_version_id"] == state["version_v2_id"], "active_version_id = v2")
    versions = body.get("versions", [])
    _assert(len(versions) == 2, "2 versions total", str(len(versions)))

    v1 = next((v for v in versions if v["id"] == state["version_id"]), None)
    v2 = next((v for v in versions if v["id"] == state["version_v2_id"]), None)

    _assert(v1 is not None, "v1 present")
    _assert(v1["status"] == "draft", "v1.status=draft")

    _assert(v2 is not None, "v2 present")
    _assert(v2["status"] == "published", "v2.status=published")
    _assert(len(v2.get("criteria", [])) == 1, "v2 has 1 criterion")
    _assert(v2["criteria"][0]["score_type"] == "integer_0_100", "v2 criterion score_type=integer_0_100")

    _ok("All consistency checks passed")
    print(f"\n  set_id          : {state['set_id']}")
    print(f"  set_name        : {state['set_name']}")
    print(f"  v1 (draft, LLM) : {state['version_id']}")
    print(f"  v2 (published)  : {state['version_v2_id']}")


# ============================================================
# Runner
# ============================================================

def main() -> None:
    print(f"\nBuilder E2E — Live DB Test")
    print(f"BASE_URL : {BASE_URL}")
    print(f"ORG_ID   : {ORG_ID}")
    print(f"TIMEOUT  : {TIMEOUT}s")

    state: dict = {}
    results: list[tuple[str, str, str]] = []

    with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT) as http:
        steps = [
            ("health_check",           lambda: test_00_health(http)),
            ("generate_preview",       lambda: test_01_generate_criteria_preview(http)),
            ("generate_and_create",    lambda: test_02_generate_and_create(http, state)),
            ("get_after_create",       lambda: test_03_get_set_after_create(http, state)),
            ("add_manual_version",     lambda: test_04_add_manual_version(http, state)),
            ("publish_version",        lambda: test_05_publish_version(http, state)),
            ("list_sets",              lambda: test_06_list_sets(http, state)),
            ("openapi_endpoints",      lambda: test_07_openapi_new_endpoints(http)),
            ("final_consistency",      lambda: test_08_final_consistency(http, state)),
        ]

        for name, fn in steps:
            try:
                fn()
                results.append((name, "PASS", ""))
            except AssertionError as exc:
                results.append((name, "FAIL", str(exc)))
                print(f"\n  !! Aborting remaining steps due to failure in {name}")
                break
            except Exception as exc:
                results.append((name, "ERROR", str(exc)))
                print(f"\n  !! Unexpected error in {name}: {exc}")
                import traceback
                traceback.print_exc()
                break

    # ---- Summary ----
    print(f"\n{'='*64}")
    print("  SUMMARY")
    print(f"{'='*64}\n")
    all_pass = True
    for name, status, detail in results:
        mark = "PASS" if status == "PASS" else "FAIL"
        line = f"  [{mark}] {name}"
        if detail:
            line += f"  —  {detail[:80]}"
        print(line)
        if status != "PASS":
            all_pass = False

    print()
    if all_pass:
        print("  All tests passed!")
    else:
        print("  Some tests FAILED (see above).")
        sys.exit(1)


if __name__ == "__main__":
    main()
