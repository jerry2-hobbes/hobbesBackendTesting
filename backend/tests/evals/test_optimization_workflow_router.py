import json

import pytest

from evals.optimization_workflow_router import (
    ApplyReviewedPromptRequest,
    _post_change_scores_from_sources,
    _public_workflow_config,
    _review_artifacts_from_sources,
)


def test_review_artifacts_from_sources_accepts_json_string_lists():
    run_data = {
        "failure_patterns": json.dumps(
            [
                {
                    "pattern_id": "P1",
                    "pattern_name": "Generic opener",
                    "description": "Opening is too generic",
                    "evaluators_affected": ["greeting"],
                    "severity": "medium",
                    "example_reasoning": ["Greeting did not tailor to persona."],
                }
            ]
        ),
        "changes_proposed": json.dumps(
            [
                {
                    "change_id": "C1",
                    "action": "replace",
                    "section_name": "OPENING OVERRIDE",
                    "rationale": "Personalize opener for inbound traffic.",
                    "original_text": "Hello there.",
                    "new_text": "Welcome inbound buyers.",
                }
            ]
        ),
        "prompt_diff": "diff summary",
    }

    artifacts = _review_artifacts_from_sources({}, run_data)

    assert artifacts is not None
    assert len(artifacts.failure_patterns) == 1
    assert artifacts.failure_patterns[0].pattern_name == "Generic opener"
    assert len(artifacts.proposed_changes) == 1
    assert artifacts.proposed_changes[0].change_id == "C1"
    assert artifacts.diff_summary == "diff summary"


def test_review_artifacts_from_sources_includes_correction_warnings():
    workflow_config = {
        "_review_artifacts": {
            "feedback_summary": "Greeting feels generic.",
            "changes_summary": "No safe changes proposed.",
            "correction_warnings": [
                "Requested change is outside editable scope.",
                "No minimal wording change was identified.",
            ],
        }
    }

    artifacts = _review_artifacts_from_sources(workflow_config, None)

    assert artifacts is not None
    assert artifacts.feedback_summary == "Greeting feels generic."
    assert artifacts.changes_summary == "No safe changes proposed."
    assert artifacts.correction_warnings == [
        "Requested change is outside editable scope.",
        "No minimal wording change was identified.",
    ]


def test_public_workflow_config_strips_internal_runtime_fields():
    config = {
        "_review_artifacts": {"updated_prompt": "draft"},
        "_approved_prompt_text": "approved",
        "_approved_summary": "short summary",
        "_approved_full_summary": "long summary",
        "_post_review_action": "run_scores",
        "_entrypoint": "generate_changes",
        "enable_ab_test": True,
    }

    public = _public_workflow_config(config)

    assert public == {"enable_ab_test": True}


def test_post_change_scores_from_sources_reads_nested_preview_scores():
    summary = _post_change_scores_from_sources(
        {
            "post_change_scores": {
                "score_averages": {"greeting": 0.72, "discovery": 0.81},
                "total_items": 8,
                "scored_items": 7,
            }
        }
    )

    assert summary is not None
    assert summary.score_averages == {"greeting": 0.72, "discovery": 0.81}
    assert summary.total_items == 8
    assert summary.scored_items == 7


@pytest.mark.parametrize(
    ("payload", "error_substring"),
    [
        ({"updated_prompt": "   "}, "updated_prompt"),
        ({"summary": "   "}, "summary"),
        ({"full_summary": "   "}, "full_summary"),
        ({"action": "run_scores", "enable_ab_test": True}, "run_scores"),
        ({"action": "save", "enable_ab_test": True}, "save"),
        ({"action": "run_ab_test", "enable_ab_test": False}, "run_ab_test"),
    ],
)
def test_apply_reviewed_prompt_request_rejects_invalid_action_combinations(payload, error_substring):
    with pytest.raises(ValueError) as exc_info:
        ApplyReviewedPromptRequest.model_validate(payload)

    assert error_substring in str(exc_info.value)
