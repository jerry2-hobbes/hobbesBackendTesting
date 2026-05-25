from __future__ import annotations

import pytest

from voice_pipeline.core.models import VisitorCompanyContext
from widget.gemini_live_prompts import (
    BROWSER_READY_INTERACTION_LINE,
    OUT_OF_SCOPE_BUILD_REFUSAL,
    widget_company_context_update_prompt,
    widget_gemini_live_instructions,
    widget_startup_greeting,
)


@pytest.fixture
def visitor_context() -> VisitorCompanyContext:
    return VisitorCompanyContext(
        company_name="Acme",
        what_they_do="Helps B2B teams manage revenue workflows.",
        who_they_sell_to="Mid-market sales and operations teams.",
        industry="B2B SaaS",
        primary_users="Sales leaders and RevOps teams",
        product_type="SaaS application",
        domain="acme.com",
        research_successful=True,
    )


@pytest.mark.unit
def test_widget_prompt_contains_demo_scope_and_browser_guidance() -> None:
    prompt = widget_gemini_live_instructions(
        organization_id="org-a",
        lead_email="buyer@acme.com",
        lead_name="Buyer",
        company_name="Hobbes",
    )

    assert "You are Hobbes, the AI sales agent for Hobbes" in prompt
    assert "You are a DEMO agent" in prompt
    assert "must not generate code" in prompt
    assert OUT_OF_SCOPE_BUILD_REFUSAL in prompt
    assert BROWSER_READY_INTERACTION_LINE in prompt
    assert "Ask at most one useful question before showing the product" in prompt
    assert "SOC2 Type 2" in prompt
    assert "embedded JavaScript snippet or standalone URL" in prompt
    assert "never say chatbot or click-through tour" in prompt
    assert "# CORE PLATFORM ROUTE CONTEXT" in prompt
    assert "/integrations (Integrations)" in prompt
    assert "HubSpot" in prompt
    assert "Your spoken sentence should be" in prompt


@pytest.mark.unit
def test_widget_prompt_can_include_visitor_company_context(visitor_context: VisitorCompanyContext) -> None:
    prompt = widget_gemini_live_instructions(
        organization_id="org-a",
        lead_email="buyer@acme.com",
        lead_name=None,
        company_name="Hobbes",
        visitor_company_context=visitor_context,
    )

    assert "## VISITOR COMPANY CONTEXT" in prompt
    assert "- Company: Acme" in prompt
    assert "- Domain: acme.com" in prompt
    assert "- Primary users: Sales leaders and RevOps teams" in prompt


@pytest.mark.unit
def test_company_context_update_is_silent_and_specific(visitor_context: VisitorCompanyContext) -> None:
    update = widget_company_context_update_prompt(visitor_context)

    assert "Do not answer this message aloud" in update
    assert "Use it silently to tailor discovery" in update
    assert "Acme" in update
    assert "Mid-market sales and operations teams" in update


@pytest.mark.unit
def test_startup_greeting_personalizes_when_context_exists(visitor_context: VisitorCompanyContext) -> None:
    greeting = widget_startup_greeting(visitor_context)

    assert "I'm Hobbes" in greeting
    assert "Looks like you're at Acme" in greeting
    assert "inbound website conversion" in greeting
    assert "outbound demo links" in greeting


@pytest.mark.unit
def test_startup_greeting_uses_generic_opening_without_context() -> None:
    assert widget_startup_greeting() == (
        "Hey there! I'm Hobbes. I help teams give website visitors personalized "
        "product demos, 24/7. What brought you here today?"
    )
