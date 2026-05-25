"""Auto-generate a starter Evaluator after the first onboarding interview.

Triggered as a fire-and-forget background task from
``onboarding/public_router.public_complete_interview``. Only fires when the
org has zero existing custom eval sets — never overwrites the user's work.

The resulting set contains:
  * One global "Grounded helpfulness" criterion (always).
  * Up to N=4 topic-derived criteria, one per confirmed topic summary, ranked
    by ``confidence_level`` desc, that give the LLM judge concrete guidance
    pulled directly from the customer's own onboarding transcript.

All criteria are persisted as a draft so the user reviews and publishes
before any simulation scoring uses them.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Optional

logger = logging.getLogger(__name__)


# Module-level set keeps fire-and-forget asyncio tasks alive until they
# complete; without it the GC may collect the task reference mid-run.
# Mirrors the pattern in scheduled_pipeline_service._background_tasks and
# knowledge_gap_dispatch._background_tasks.
_background_tasks: set[asyncio.Task] = set()


GLOBAL_CRITERION_DESCRIPTION = (
    "Score whether the agent's reply was grounded in the org's training "
    "knowledge, accurately answered the buyer's question, and stayed in the "
    "agent's defined voice. Penalize hallucinated facts, off-topic tangents, "
    "and answers that contradict the topic summaries."
)

TOPIC_CRITERION_TEMPLATE = (
    "Score whether the agent's reply aligns with the org's stated guidance "
    "on '{topic_name}'. The org defined this topic as follows during "
    "onboarding:\n\n{summary}\n\n"
    "Reward responses that honor this guidance precisely. Penalize responses "
    "that contradict it, ignore it when relevant, or paraphrase it "
    "inaccurately. Where the guidance itself notes that something is unclear, "
    "undefined, or 'not yet elaborated', do not penalize the agent for not "
    "having a definitive answer — score those reply moments based on whether "
    "the agent honestly flags the ambiguity instead of inventing facts."
)

MAX_TOPIC_CRITERIA = 4
GENERATED_BY = "first_interview_autogen"


def schedule_first_evaluator_autogen(
    *,
    organization_id: str,
    interviewer_id: Optional[str],
    triggered_by_session_id: Optional[str],
    actor_user_id: Optional[str],
) -> None:
    """Fire-and-forget entry point used by HTTP handlers.

    Wrapping the coroutine in a tracked task keeps the request fast and
    isolates failures from the response. All errors are logged inside the
    coroutine; this function never raises.
    """
    task = asyncio.create_task(
        auto_generate_first_evaluator(
            organization_id=organization_id,
            interviewer_id=interviewer_id,
            triggered_by_session_id=triggered_by_session_id,
            actor_user_id=actor_user_id,
        )
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def auto_generate_first_evaluator(
    *,
    organization_id: str,
    interviewer_id: Optional[str],
    triggered_by_session_id: Optional[str],
    actor_user_id: Optional[str],
) -> None:
    """Background task: build a starter EvalSet for an org's first interview."""
    try:
        if not os.getenv("GEMINI_API_KEY") and not os.getenv("GOOGLE_API_KEY"):
            logger.info(
                "First-evaluator autogen skipped (org=%s): GEMINI_API_KEY not configured",
                organization_id,
            )
            return

        from db.postgres.postgres_session import get_postgres_session
        from .custom_eval_service import CustomEvalService
        from .evaluator_builder_agent import EvaluatorBuilderAgent
        from .training_eval_context_service import TrainingEvalContextService

        async with get_postgres_session() as session:
            service = CustomEvalService(session)

            # Guard 1: idempotent — never overwrite the user's work.
            existing = await service.list_eval_sets_for_org(organization_id)
            if existing:
                logger.info(
                    "First-evaluator autogen skipped (org=%s): %d eval sets already exist",
                    organization_id, len(existing),
                )
                return

            # Guard 2: training context must exist + carry usable topic summaries.
            training_context = await TrainingEvalContextService(session).build_context(
                organization_id=organization_id,
                interviewer_id=interviewer_id,
            )
            if not training_context:
                logger.info(
                    "First-evaluator autogen skipped (org=%s): no training context",
                    organization_id,
                )
                return

            topics = _select_topic_summaries(training_context)

            # Build description list: always start with the global criterion.
            criterion_descriptions: list[dict[str, Any]] = [
                {
                    "kind": "global",
                    "name_hint": "Grounded helpfulness",
                    "description": GLOBAL_CRITERION_DESCRIPTION,
                    "topic_id": None,
                    "topic_summary": None,
                }
            ]
            for topic_id, topic in topics:
                criterion_descriptions.append(
                    {
                        "kind": "topic",
                        "name_hint": str(topic.get("topic_name") or topic_id),
                        "description": TOPIC_CRITERION_TEMPLATE.format(
                            topic_name=str(topic.get("topic_name") or topic_id),
                            summary=str(topic.get("summary") or "").strip(),
                        ),
                        "topic_id": topic_id,
                        "topic_summary": str(topic.get("summary") or "").strip(),
                    }
                )

            agent = EvaluatorBuilderAgent()

            # Fan out builder calls in parallel; tolerate per-criterion failure.
            async def _generate_one(desc: dict[str, Any]):
                try:
                    return await agent.generate(
                        description=desc["description"],
                        name_hint=desc["name_hint"],
                        training_context=training_context,
                    )
                except Exception:
                    logger.warning(
                        "Builder agent failed for criterion '%s' (org=%s); skipping",
                        desc["name_hint"], organization_id,
                        exc_info=True,
                    )
                    return None

            results = await asyncio.gather(
                *(_generate_one(desc) for desc in criterion_descriptions)
            )

            criteria_payloads: list[dict[str, Any]] = []
            for order_index, (desc, result) in enumerate(zip(criterion_descriptions, results)):
                if result is None:
                    continue
                metadata: dict[str, Any] = {
                    "generated_by": GENERATED_BY,
                    "triggered_by_session_id": triggered_by_session_id,
                    "kind": desc["kind"],
                    "key_checkpoints": result.key_checkpoints,
                    "diagnostic_tags": result.diagnostic_tags,
                }
                if desc["kind"] == "topic":
                    metadata["source_topic_id"] = desc["topic_id"]
                    metadata["source_topic_summary"] = desc["topic_summary"]
                criteria_payloads.append(
                    {
                        "key": result.suggested_slug,
                        "name": result.suggested_name,
                        "rubric": result.rubric,
                        "score_type": "integer_0_100",
                        "weight": 1.0,
                        "order_index": order_index,
                        "is_required": True,
                        "metadata": metadata,
                    }
                )

            if not criteria_payloads:
                logger.warning(
                    "First-evaluator autogen produced no criteria (org=%s); not persisting",
                    organization_id,
                )
                return

            set_name = criteria_payloads[0]["name"] or "Starter rubric"
            description = (
                "Auto-generated from your first onboarding interview. "
                "Review and edit the rubric, then publish to start scoring "
                "simulations."
            )
            custom_set = await service.create_eval_set(
                organization_id=organization_id,
                name=set_name,
                description=description,
                user_id=actor_user_id,
            )
            # Tag the set so the frontend banner can detect it without
            # walking into versions/criteria.
            custom_set.extra_metadata = {
                "generated_by": GENERATED_BY,
                "triggered_by_session_id": triggered_by_session_id,
            }
            await service.create_set_version(
                custom_set=custom_set,
                notes=(
                    "Auto-generated from your first interview — review and "
                    "publish to start scoring simulations."
                ),
                model_name="gemini-2.5-flash",
                temperature=0.0,
                criteria_payloads=criteria_payloads,
                user_id=actor_user_id,
            )
            await session.commit()
            logger.info(
                "First-evaluator autogen succeeded (org=%s): %d criteria persisted",
                organization_id, len(criteria_payloads),
            )

    except Exception:
        # Background tasks must never propagate. Log and move on.
        logger.exception(
            "First-evaluator autogen failed (org=%s)", organization_id,
        )


def _select_topic_summaries(
    training_context: dict[str, Any],
) -> list[tuple[str, dict[str, Any]]]:
    """Return up to MAX_TOPIC_CRITERIA topic entries, ranked + filtered.

    Filter:    summary["confirmed"] is True AND summary["summary"] is non-empty.
    Rank:      summary["confidence_level"] desc; tiebreak by updated_at desc;
               final tiebreak by topic_id for determinism.
    """
    knowledge_profile = training_context.get("knowledge_profile") or {}
    topic_summaries = knowledge_profile.get("confirmed_topic_summaries") or {}
    if not isinstance(topic_summaries, dict):
        return []

    eligible: list[tuple[str, dict[str, Any]]] = []
    for topic_id, topic in topic_summaries.items():
        if not isinstance(topic, dict):
            continue
        if topic.get("confirmed") is not True:
            continue
        summary_text = topic.get("summary")
        if not isinstance(summary_text, str) or not summary_text.strip():
            continue
        eligible.append((str(topic_id), topic))

    def _rank_key(entry: tuple[str, dict[str, Any]]):
        topic_id, topic = entry
        confidence = topic.get("confidence_level")
        try:
            confidence_value = float(confidence) if confidence is not None else 0.0
        except (TypeError, ValueError):
            confidence_value = 0.0
        # Sort desc by confidence, then updated_at desc, then topic_id asc for
        # determinism. Negate the strings/numbers we want descending.
        return (
            -confidence_value,
            -_isoformat_to_sortable(topic.get("updated_at")),
            topic_id,
        )

    eligible.sort(key=_rank_key)
    return eligible[:MAX_TOPIC_CRITERIA]


def _isoformat_to_sortable(value: Any) -> float:
    """Coerce an ISO-8601 string into a float for sort stability.

    Returns 0.0 on missing/unparseable values so they sort last in a desc
    sort (after we negate).
    """
    if not isinstance(value, str) or not value.strip():
        return 0.0
    from datetime import datetime
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0
