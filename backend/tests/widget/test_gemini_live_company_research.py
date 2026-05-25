from __future__ import annotations

from types import SimpleNamespace

import pytest

from widget import api as widget_api


@pytest.mark.unit
@pytest.mark.asyncio
async def test_validated_widget_research_domain_skips_personal_email(monkeypatch) -> None:
    async def fake_validate_email(_email: str):
        return SimpleNamespace(
            syntax_valid=True,
            domain_valid=True,
            is_disposable=False,
            is_personal=True,
            is_corporate=False,
            corporate_domain=None,
        )

    import email_checker.service as email_service

    monkeypatch.setattr(email_service, "validate_email", fake_validate_email)

    assert await widget_api._validated_widget_research_domain("buyer@gmail.com") is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_validated_widget_research_domain_skips_invalid_email() -> None:
    assert await widget_api._validated_widget_research_domain("not-an-email") is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_research_widget_visitor_company_context_uses_exa(monkeypatch) -> None:
    async def fake_validated_domain(_email: str) -> str:
        return "acme.com"

    class FakeExaResearch:
        def research_company_from_domain(self, domain: str):
            assert domain == "acme.com"
            return {
                "company_name": "Acme",
                "what_they_do": "Helps B2B teams manage revenue workflows.",
                "who_they_sell_to": "Mid-market sales teams.",
                "industry": "B2B SaaS",
                "primary_users": "Sales leaders",
                "product_type": "SaaS application",
            }

    monkeypatch.setattr(widget_api, "_validated_widget_research_domain", fake_validated_domain)
    monkeypatch.setattr(widget_api, "get_exa_company_research_service", lambda: FakeExaResearch())

    context = await widget_api._research_widget_visitor_company_context("buyer@acme.com")

    assert context is not None
    assert context.company_name == "Acme"
    assert context.domain == "acme.com"
    assert context.primary_users == "Sales leaders"
    assert context.research_successful is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_research_widget_visitor_company_context_falls_back_when_exa_fails(monkeypatch) -> None:
    async def fake_validated_domain(_email: str) -> str:
        return "acme.com"

    class FakeExaResearch:
        def research_company_from_domain(self, _domain: str):
            return None

    monkeypatch.setattr(widget_api, "_validated_widget_research_domain", fake_validated_domain)
    monkeypatch.setattr(widget_api, "get_exa_company_research_service", lambda: FakeExaResearch())

    assert await widget_api._research_widget_visitor_company_context("buyer@acme.com") is None


@pytest.mark.unit
def test_merge_widget_gemini_incremental_text_replaces_recent_repeated_phrase() -> None:
    previous = (
        "We can pre-fill visitor info and add extra context here. "
        "So that's the Context Packs manager."
    )
    next_text = (
        "So that's the Context Packs manager. You can pre-fill visitor details "
        "and inject context."
    )

    assert widget_api._merge_widget_gemini_incremental_text(previous, next_text) == (
        "We can pre-fill visitor info and add extra context here. "
        "So that's the Context Packs manager. You can pre-fill visitor details "
        "and inject context."
    )


@pytest.mark.unit
def test_merge_widget_gemini_incremental_text_collapses_adjacent_phrase_loop() -> None:
    text = (
        "So that's the Context Packs manager. So that's the Context Packs manager. "
        "You can pre-fill visitor details."
    )

    assert widget_api._merge_widget_gemini_incremental_text("", text) == (
        "So that's the Context Packs manager. You can pre-fill visitor details."
    )
