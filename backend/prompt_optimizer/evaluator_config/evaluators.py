"""
Static Evaluator Configuration.

This file contains the cached list of evaluators from Langfuse.
Instead of fetching evaluators dynamically each time, we use this static list.

To update this list when evaluators change in Langfuse, run:
    python -m prompt_optimizer.scripts.sync_evaluators --update
"""

from typing import NamedTuple


class EvaluatorConfig(NamedTuple):
    """Configuration for a single evaluator."""
    name: str
    evaluator_type: str  # "dataset", "traces", "custom", or "other"
    description: str = ""


# Static list of evaluators - Last synced: 2026-03-02 15:13:56 UTC (custom::* re-added 2026-03-02)
# Run `python -m prompt_optimizer.scripts.sync_evaluators --update` to refresh
EVALUATORS: list[EvaluatorConfig] = [
    # === Dataset Evaluators ===
    EvaluatorConfig(
        name="Sales Booking Validator Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Agentic Flow Control Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Booking CTA Quality Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Call-to-Action Execution Quality Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Conversation Arc Quality Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Discovery Execution Integrity Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Dynamic Adaptation Capability Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Emotional Tone & Presence Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Grounding & Guardrail Compliance Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Intent Progression Management Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Objection Handling Quality Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Personalization Depth Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Problem Signal Understanding Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Question Handling & Focus Recovery Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Reasoning-to-Workflow Alignment Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Response Precision & Brevity Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Sales Discovery Validator Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    EvaluatorConfig(
        name="Voice Delivery Quality Dataset",
        evaluator_type="dataset",
        description="Evaluates on dataset items",
    ),
    
    # === Traces Evaluators ===
    EvaluatorConfig(
        name="Agentic Flow Control Traces",
        evaluator_type="traces",
        description="Evaluates on live traces",
    ),
    EvaluatorConfig(
        name="Call-to-Action Execution Quality Traces",
        evaluator_type="traces",
        description="Evaluates on live traces",
    ),
    EvaluatorConfig(
        name="Discovery Execution Integrity Trace",
        evaluator_type="traces",
        description="Evaluates on live traces",
    ),
    EvaluatorConfig(
        name="Dynamic Adaptation Capability Traces",
        evaluator_type="traces",
        description="Evaluates on live traces",
    ),
    EvaluatorConfig(
        name="Grounding & Guardrail Compliance Traces",
        evaluator_type="traces",
        description="Evaluates on live traces",
    ),
    EvaluatorConfig(
        name="Intent Progression Management Traces",
        evaluator_type="traces",
        description="Evaluates on live traces",
    ),
    EvaluatorConfig(
        name="Problem Signal Understanding Trace",
        evaluator_type="traces",
        description="Evaluates on live traces",
    ),
    EvaluatorConfig(
        name="Question Handling & Focus Recovery Traces",
        evaluator_type="traces",
        description="Evaluates on live traces",
    ),
    EvaluatorConfig(
        name="Reasoning-to-Workflow Alignment Traces",
        evaluator_type="traces",
        description="Evaluates on live traces",
    ),
    EvaluatorConfig(
        name="Response Precision & Brevity Traces",
        evaluator_type="traces",
        description="Evaluates on live traces",
    ),
    EvaluatorConfig(
        name="Sales Booking Validator Traces v2",
        evaluator_type="traces",
        description="Evaluates on live traces",
    ),
    
    # === Custom (Backend-Scored) Evaluators ===
    # These are scored by our own backend (custom_eval_service.py) and uploaded
    # to Langfuse under the pattern custom::<set_slug>::<criterion_key>.
    # They must be listed here so score-polling pipelines fetch them.
    EvaluatorConfig(
        name="custom::greeting_quality",
        evaluator_type="custom",
        description="Backend-scored: greeting quality criterion",
    ),
    EvaluatorConfig(
        name="custom::objection_handling",
        evaluator_type="custom",
        description="Backend-scored: objection handling criterion",
    ),
    
    # === Other Evaluators ===
    EvaluatorConfig(
        name="Booking CTA Quality v2",
        evaluator_type="other",
        description="General evaluator",
    ),
    EvaluatorConfig(
        name="Correctness",
        evaluator_type="other",
        description="General evaluator",
    ),
    EvaluatorConfig(
        name="Sales Booking Validator",
        evaluator_type="other",
        description="General evaluator",
    ),
    EvaluatorConfig(
        name="Sales Booking Validator v2",
        evaluator_type="other",
        description="General evaluator",
    ),
    EvaluatorConfig(
        name="Sales Discovery Validator",
        evaluator_type="other",
        description="General evaluator",
    ),
    EvaluatorConfig(
        name="Sales Discovery Validator v2",
        evaluator_type="other",
        description="General evaluator",
    ),
]


def get_evaluator_names(
    include_types: list[str] | None = None,
    exclude_types: list[str] | None = None,
) -> list[str]:
    """
    Get list of evaluator names, optionally filtered by type.
    
    Args:
        include_types: Only include these types (e.g., ["dataset", "traces"])
        exclude_types: Exclude these types
        
    Returns:
        List of evaluator names
    """
    result = []
    for e in EVALUATORS:
        if include_types and e.evaluator_type not in include_types:
            continue
        if exclude_types and e.evaluator_type in exclude_types:
            continue
        result.append(e.name)
    return result


def get_all_evaluator_names() -> list[str]:
    """Get all evaluator names."""
    return [e.name for e in EVALUATORS]


def get_evaluator_count() -> int:
    """Get total number of evaluators."""
    return len(EVALUATORS)
