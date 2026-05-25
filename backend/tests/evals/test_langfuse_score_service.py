from __future__ import annotations

from evals.langfuse_score_service import LangfuseScoreService


def test_build_scores_dict_sets_canonical_langfuse_shape():
    payload = LangfuseScoreService.build_scores_dict(
        [
            {
                "name": "Discovery Quality Dataset",
                "value": 95.0,
                "comment": "Strong discovery",
                "source": "langfuse",
                "created_at": "2026-03-11T01:02:03Z",
            }
        ]
    )

    assert payload == {
        "Discovery Quality Dataset": {
            "score": 95.0,
            "reasoning": "Strong discovery",
            "source": "langfuse",
            "created_at": "2026-03-11T01:02:03Z",
        }
    }


def test_build_scores_dict_defaults_source_to_langfuse():
    payload = LangfuseScoreService.build_scores_dict(
        [{"name": "Evaluator", "value": 80.0, "comment": ""}]
    )

    assert payload["Evaluator"]["source"] == "langfuse"


def test_merge_scores_preserves_existing_and_overwrites_duplicates():
    merged = LangfuseScoreService.merge_scores(
        {
            "A": {"score": 10.0, "reasoning": "old"},
            "B": {"score": 20.0, "reasoning": "stay"},
        },
        {
            "A": {"score": 99.0, "reasoning": "new"},
        },
    )

    assert merged == {
        "A": {"score": 99.0, "reasoning": "new"},
        "B": {"score": 20.0, "reasoning": "stay"},
    }
