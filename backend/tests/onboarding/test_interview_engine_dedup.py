from types import SimpleNamespace

import pytest

from onboarding.services.interview_engine import AdaptiveInterviewEngine


pytestmark = pytest.mark.unit


def _entry(speaker: str, content: str):
    return SimpleNamespace(speaker=speaker, content=content)


def test_remaining_topic_questions_excludes_already_asked_items() -> None:
    engine = AdaptiveInterviewEngine.__new__(AdaptiveInterviewEngine)
    topic = {
        "questions": [
            {
                "question": "What are the most common questions prospects ask?",
                "follow_ups": [
                    "What pricing questions do prospects typically ask?",
                    "Are there technical questions that come up frequently?",
                ],
            }
        ]
    }
    history = [
        _entry("interviewer", "What are the most common questions prospects ask?"),
        _entry("user", "Mostly around pricing."),
    ]

    remaining = engine._get_remaining_topic_questions(topic, history)

    assert "What are the most common questions prospects ask?" not in remaining
    assert "What pricing questions do prospects typically ask?" in remaining


def test_repetitive_question_detection_catches_close_paraphrases() -> None:
    engine = AdaptiveInterviewEngine.__new__(AdaptiveInterviewEngine)
    history = [
        _entry("interviewer", "What pricing questions do prospects typically ask?"),
    ]

    assert engine._is_question_repetitive(
        "Which pricing questions do prospects usually ask?",
        history,
    )


def test_finalize_follow_up_question_uses_remaining_rubric_question_when_generated_one_repeats() -> None:
    engine = AdaptiveInterviewEngine.__new__(AdaptiveInterviewEngine)
    topic = {
        "questions": [
            {
                "question": "What are the most common questions prospects ask?",
                "follow_ups": [
                    "What pricing questions do prospects typically ask?",
                ],
            }
        ]
    }
    history = [
        _entry("interviewer", "What are the most common questions prospects ask?"),
        _entry("user", "They usually ask about integrations."),
    ]

    finalized = engine._finalize_follow_up_question(
        generated_text="What are the most common questions prospects ask?",
        topic=topic,
        history=history,
        analysis={"suggested_follow_up": None},
    )

    assert finalized == "What pricing questions do prospects typically ask?"


def test_overall_confidence_uses_active_rubric_topics_not_unrelated_zero_fields() -> None:
    rubric = {
        "topics": [
            {"id": "product_overview", "target_fields": ["company_prompt_body", "company_name"]},
            {"id": "pricing", "target_fields": ["company_prompt_body", "pricing_summary"]},
        ]
    }
    field_confidence = {
        "company_prompt_body": 0.9,
        "company_name": 0.9,
        "pricing_summary": 0.9,
        "legacy_zero_1": 0.0,
        "legacy_zero_2": 0.0,
        "entry_modal_title": 0.0,
    }

    overall = AdaptiveInterviewEngine.compute_overall_confidence(rubric, field_confidence)

    assert overall == pytest.approx(0.9)


def test_overall_confidence_falls_back_to_all_fields_without_rubric_topics() -> None:
    overall = AdaptiveInterviewEngine.compute_overall_confidence(
        {},
        {"company_prompt_body": 0.75, "pricing_summary": 0.25, "unused": 0.0},
    )

    assert overall == pytest.approx(1.0 / 3.0)


def test_overall_confidence_averages_topic_scores_not_distinct_field_scores() -> None:
    rubric = {
        "topics": [
            {"id": "topic_a", "target_fields": ["shared", "field_a"]},
            {"id": "topic_b", "target_fields": ["shared", "field_b"]},
        ]
    }
    field_confidence = {"shared": 1.0, "field_a": 0.0, "field_b": 1.0}

    overall = AdaptiveInterviewEngine.compute_overall_confidence(rubric, field_confidence)

    assert overall == pytest.approx(0.75)
