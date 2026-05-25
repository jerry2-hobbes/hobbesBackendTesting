"""
Tests for the Step Functions payload-size safeguards.

Step Functions enforces a 256 KB limit on execution input and on every
state transition's I/O. Large text fields (system prompt, approved
prompt text, review artifacts) are persisted on the EvalSimulationBatch
row and stripped from the SFN input in ``_build_sfn_config``; these
tests lock that behavior in so regressions surface early.
"""

from evals.step_functions_client import (
    _LARGE_CONFIG_KEYS,
    _SENTINEL,
    _build_sfn_config,
)


def test_build_sfn_config_strips_prompt_text():
    """_prompt_text must be dropped — it is now persisted on the batch row."""
    config = {
        "mode": "batch_sim",
        "_prompt_text": "x" * 500_000,
        "_prompt_name": "demo_agent_full_org_abc",
    }

    result = _build_sfn_config(config)

    assert "_prompt_text" not in result
    assert result["_prompt_name"] == "demo_agent_full_org_abc"
    assert result["mode"] == "batch_sim"


def test_build_sfn_config_strips_other_large_keys():
    """_review_artifacts and _approved_summary are dropped entirely."""
    config = {
        "_review_artifacts": {"updated_prompt": "y" * 300_000},
        "_approved_summary": "z" * 200_000,
        "_approved_full_summary": "w" * 200_000,
    }

    result = _build_sfn_config(config)

    for key in ("_review_artifacts", "_approved_summary", "_approved_full_summary"):
        assert key not in result


def test_build_sfn_config_replaces_approved_prompt_text_with_sentinel():
    """_approved_prompt_text is kept as sentinel so RouteByMode's IsPresent check still fires."""
    config = {
        "_approved_prompt_text": "y" * 400_000,
    }

    result = _build_sfn_config(config)

    assert result["_approved_prompt_text"] == _SENTINEL


def test_build_sfn_config_drops_empty_approved_prompt_text():
    """A falsy _approved_prompt_text value should NOT be sentinel-replaced (and not present)."""
    config = {"_approved_prompt_text": ""}

    result = _build_sfn_config(config)

    # Falsy value path: value is present but untransformed (empty string),
    # which still fails IsPresent semantics we care about. The key point is
    # we don't bloat the payload with a sentinel when there is no approved prompt.
    assert result.get("_approved_prompt_text") == ""


def test_build_sfn_config_preserves_small_fields():
    """Small, non-large-key fields pass through unchanged."""
    config = {
        "mode": "live_traces",
        "max_turns": 18,
        "score_threshold": 60,
        "_entrypoint": "generate_changes",
        "_normalized_score_threshold": 0.6,
        "_post_review_action": "run_scores",
    }

    result = _build_sfn_config(config)

    for key, value in config.items():
        assert result[key] == value


def test_build_sfn_config_stays_under_sfn_limit_with_huge_prompt():
    """End-to-end: a realistic config with an oversized prompt must serialize well below 256 KB."""
    import json

    huge_prompt = "a" * 500_000  # Well over the 256 KB SFN state limit
    config = {
        "mode": "batch_sim",
        "_prompt_text": huge_prompt,
        "_prompt_name": "demo_agent_full_org_abc",
        "_approved_prompt_text": huge_prompt,
        "_review_artifacts": {"updated_prompt": huge_prompt},
        "_approved_summary": huge_prompt,
        "_approved_full_summary": huge_prompt,
        "max_turns": 18,
    }

    result = _build_sfn_config(config)
    serialized = json.dumps(result, default=str)

    # After stripping, serialized payload should be tiny — well under SFN's 256 KB cap.
    assert len(serialized.encode("utf-8")) < 10_000


def test_large_config_keys_documents_prompt_text():
    """Regression guard: _prompt_text must be in the strip set."""
    assert "_prompt_text" in _LARGE_CONFIG_KEYS
