"""Tests for user-supplied guidance flowing into persona generation."""

import pytest

from evals.schemas import PersonaGenerateRequest
from evals.services import _build_persona_generation_prompt


def test_persona_generate_request_defaults_to_representative():
    request = PersonaGenerateRequest(
        dataset_name="Enterprise Buyers",
        organization_id="aaca0efd-d49a-4179-887e-89d2d7853096",
    )

    assert request.population_kind == "representative"
    assert request.description is None


def test_persona_generate_request_accepts_targeted_with_description():
    request = PersonaGenerateRequest(
        dataset_name="RegOps Skeptics",
        organization_id="aaca0efd-d49a-4179-887e-89d2d7853096",
        population_kind="targeted",
        description="Skeptical mid-market RevOps leaders evaluating point solutions.",
    )

    assert request.population_kind == "targeted"
    assert request.description.startswith("Skeptical")


def test_persona_generate_request_rejects_invalid_kind():
    with pytest.raises(ValueError):
        PersonaGenerateRequest(
            dataset_name="x",
            organization_id="aaca0efd-d49a-4179-887e-89d2d7853096",
            population_kind="other",  # type: ignore[arg-type]
        )


def test_prompt_includes_targeted_segment_block_when_description_provided():
    prompt = _build_persona_generation_prompt(
        num_personas=5,
        dataset_name="Enterprise Buyers",
        user_description="Mid-market RevOps leaders evaluating point solutions.",
    )

    assert "TARGETED SEGMENT" in prompt
    assert "Mid-market RevOps leaders evaluating point solutions." in prompt


def test_targeted_prompt_does_not_tell_llm_to_vary_across_roles_or_industries():
    """Regression: with user guidance, the prompt must NOT instruct the LLM
    to vary across roles (IC/manager/director/VP/executive) or industries —
    that primes it to spread across the role ladder and ignore the segment.
    """
    prompt = _build_persona_generation_prompt(
        num_personas=5,
        dataset_name="RevOps Leaders",
        user_description="Mid-market RevOps leaders evaluating point solutions.",
    )

    # The "Vary across Roles" and "Industries (SaaS, healthcare, fintech...)"
    # cues must not appear when a segment is specified.
    assert "Vary across:" not in prompt
    assert "IC, manager, director, VP, executive" not in prompt
    assert "SaaS, healthcare, fintech" not in prompt
    # Instead, we expect "vary within the segment" framing.
    assert "WITHIN" in prompt or "within" in prompt
    # And an explicit anti-drift instruction.
    assert "do not drift" in prompt.lower() or "must fit" in prompt.lower()


def test_targeted_segment_block_comes_before_examples():
    """The segment description must precede the few-shot examples so the
    LLM sees the constraint before the example variety."""
    prompt = _build_persona_generation_prompt(
        num_personas=5,
        dataset_name="RevOps Leaders",
        user_description="Mid-market RevOps leaders evaluating point solutions.",
    )

    assert prompt.index("TARGETED SEGMENT") < prompt.index("FEW-SHOT EXAMPLES")


def test_prompt_omits_targeted_block_when_description_blank():
    prompt = _build_persona_generation_prompt(
        num_personas=5,
        dataset_name="Enterprise Buyers",
        user_description="",
    )

    assert "TARGETED SEGMENT" not in prompt
    # Representative mode keeps the original "vary across" guidance.
    assert "Vary across:" in prompt
    assert "IC, manager, director, VP, executive" in prompt


def test_prompt_strips_whitespace_only_description():
    prompt = _build_persona_generation_prompt(
        num_personas=5,
        dataset_name="Enterprise Buyers",
        user_description="   \n  ",
    )

    assert "TARGETED SEGMENT" not in prompt
