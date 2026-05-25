from evals.services import _build_persona_generation_prompt


def test_persona_prompt_includes_interviewer_context_when_provided():
    interviewer_context = (
        "### Structured Business Facets\n"
        '{"product": {"name": "Acme Platform"}, "target_audience": {"description": "B2B sales teams"}}'
    )

    prompt = _build_persona_generation_prompt(
        num_personas=4,
        dataset_name="Mid-market SaaS buyers",
        interviewer_context=interviewer_context,
    )

    assert "ONBOARDING INTERVIEW CONTEXT (organization-specific):" in prompt
    assert interviewer_context in prompt
    assert "Generate 4 new, unique personas" in prompt
    assert "Mid-market SaaS buyers" in prompt


def test_persona_prompt_omits_interviewer_context_when_empty():
    prompt = _build_persona_generation_prompt(
        num_personas=3,
        dataset_name="C-suites from multiple companies",
        interviewer_context="",
    )

    assert "ONBOARDING INTERVIEW CONTEXT (organization-specific):" not in prompt
    assert "Generate 3 new, unique personas" in prompt
    assert "C-suites from multiple companies" in prompt
