"""
Shared rubric-construction helpers for the onboarding interview surfaces.

These were originally defined inline in ``onboarding/public_router.py``.
They are extracted here so non-router callers (notably ``GapTrainingService``)
can use them without creating a service-to-router dependency.

The public router re-exports these under their original underscore-prefixed
names for backwards compatibility — see ``onboarding/public_router.py``.
"""

from typing import Optional

from ..schemas import TopicSummary
from .interview_planner_service import (
    COMPANY_PROMPT_FIELD,
    INTERVIEW_TOPICS,
    InterviewPlannerService,
)


def extract_topic_summaries(rubric: dict) -> list[TopicSummary]:
    """Extract lightweight topic summaries from an interview rubric."""
    topics = rubric.get("topics", [])
    return [
        TopicSummary(index=i, id=t.get("id", ""), name=t.get("name", f"Topic {i+1}"))
        for i, t in enumerate(topics)
    ]


def build_sidebar_for_interviewer(interviewer, rubric: dict, entries=None, corrections=None):
    """Build sidebar knowledge from interviewer synthesis + session data."""
    synthesis = interviewer.synthesis if interviewer else None
    topics = rubric.get("topics", [])
    return InterviewPlannerService.build_sidebar_knowledge(
        synthesis=synthesis,
        topics=topics,
        entries=entries,
        corrections=corrections,
    )


def build_focused_open_question_rubric(
    interviewer,
    *,
    forced_questions: Optional[list[dict]] = None,
) -> dict:
    """
    Build a fresh rubric that asks only the supplied open questions.

    When ``forced_questions`` is provided, those entries drive the rubric
    instead of the interviewer's canonical ``knowledge_profile.open_questions``.
    The shape of each forced question matches the canonical entries the
    grouping logic already understands: ``question`` (or ``title`` /
    ``topic_name``) for the question text, and optional ``topic_id`` /
    ``topic_name`` for grouping. Any additional keys on the dict are
    ignored by this builder.

    When ``forced_questions`` is ``None``, falls back to the interviewer's
    canonical open questions — preserving the original public-router behavior.
    """
    if forced_questions is not None:
        open_questions = list(forced_questions)
    else:
        profile = getattr(interviewer, "knowledge_profile", None)
        open_questions = list(getattr(profile, "open_questions", []) or [])

    existing_rubric = interviewer.interview_rubric or {}
    if not open_questions:
        return existing_rubric

    topic_definitions = {
        str(topic.get("id")): topic
        for topic in INTERVIEW_TOPICS
        if topic.get("id")
    }
    grouped_topics: dict[str, dict] = {}

    for index, item in enumerate(open_questions):
        if not isinstance(item, dict):
            continue
        question_text = (
            str(item.get("question") or item.get("title") or item.get("topic_name") or "").strip()
        )
        if not question_text:
            continue

        explicit_topic_id = str(item.get("topic_id") or "").strip()
        base_topic = topic_definitions.get(explicit_topic_id)

        if explicit_topic_id and base_topic:
            # Case 1: topic_id matches a canonical INTERVIEW_TOPICS entry
            group_key = explicit_topic_id
        elif explicit_topic_id:
            # Case 2: topic_id present but not in INTERVIEW_TOPICS — use it as-is
            group_key = explicit_topic_id
        else:
            # Case 3: no topic_id — group all under a single general_followup topic
            group_key = "general_followup"

        topic_entry = grouped_topics.get(group_key)
        if not topic_entry:
            if base_topic:
                topic_name = base_topic.get("name", explicit_topic_id)
                target_fields = list(base_topic.get("target_fields") or [])
            elif explicit_topic_id:
                # Derive a human-readable name from the topic_id
                topic_name = (
                    item.get("topic_name")
                    or explicit_topic_id.replace("_", " ").title()
                )
                target_fields = [COMPANY_PROMPT_FIELD]
            else:
                topic_name = "General Follow-ups"
                target_fields = [COMPANY_PROMPT_FIELD]

            topic_entry = {
                "id": group_key,
                "name": item.get("topic_name") or topic_name,
                "description": "Resolve a remaining canonical knowledge gap.",
                "target_fields": target_fields,
                "questions": [],
                "forced_by_open_questions": True,
            }
            grouped_topics[group_key] = topic_entry

        topic_entry["questions"].append(
            {
                "question": question_text,
                "follow_ups": [
                    "What should the agent say or do once it knows this?",
                    "Are there any conditions, exceptions, or nuances it should keep in mind?",
                ],
            }
        )

    topics = list(grouped_topics.values())
    if not topics:
        return existing_rubric

    return {
        "topics": topics,
        "initial_confidence": dict(existing_rubric.get("initial_confidence") or {}),
        "knowledge_gaps": list(existing_rubric.get("knowledge_gaps") or []),
        "total_topics": len(topics),
        "asset_summary": dict(existing_rubric.get("asset_summary") or {}),
        "canonical_open_questions": open_questions,
    }
