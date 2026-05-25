import pytest

pytest.importorskip("pipecat", reason="pipecat is an optional voice dependency")

import voice_pipeline.api as phone_api


class _FakeSession:
    def __init__(self):
        self.metadata = {}
        self.visitor_company_context = None


class _FakeSessionRepository:
    def __init__(self, session):
        self.session = session
        self.updated_session = None

    async def get_by_call_id(self, _call_id):
        return self.session

    async def update_session(self, session):
        self.updated_session = session
        return session


class _FakeAgentManager:
    def __init__(self):
        self.injected = None
        self.skipped = None

    async def inject_company_context(self, call_id, context):
        self.injected = (call_id, context)
        return True

    async def skip_research(self, call_id):
        self.skipped = call_id
        return True


class _FakeExaResearchService:
    def __init__(self, result):
        self.result = result

    def research_company_from_domain(self, _domain):
        return self.result


@pytest.mark.asyncio
async def test_run_background_research_injects_company_context(monkeypatch):
    fake_session = _FakeSession()
    fake_repo = _FakeSessionRepository(fake_session)
    fake_manager = _FakeAgentManager()
    fake_service = _FakeExaResearchService(
        {
            "company_name": "Acme",
            "what_they_do": "Workflow automation software.",
            "who_they_sell_to": "Mid-market operations teams.",
            "industry": "B2B SaaS",
            "primary_users": "Operations managers",
            "product_type": "SaaS application",
            "tone_hints": "professional",
        }
    )

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", fake_repo)
    monkeypatch.setattr(phone_api, "get_exa_company_research_service", lambda: fake_service)

    call_id = "00000000-0000-0000-0000-000000000321"
    await phone_api._run_background_research(call_id, "acme.com", fake_manager)

    assert fake_repo.updated_session is fake_session
    assert fake_session.visitor_company_context is not None
    assert fake_session.visitor_company_context.company_name == "Acme"
    assert fake_manager.injected is not None
    assert fake_manager.injected[0] == call_id
    assert fake_manager.skipped is None


@pytest.mark.asyncio
async def test_run_background_research_marks_skipped_when_no_result(monkeypatch):
    fake_session = _FakeSession()
    fake_repo = _FakeSessionRepository(fake_session)
    fake_manager = _FakeAgentManager()
    fake_service = _FakeExaResearchService(None)

    monkeypatch.setattr(phone_api, "_SESSION_REPOSITORY", fake_repo)
    monkeypatch.setattr(phone_api, "get_exa_company_research_service", lambda: fake_service)

    call_id = "00000000-0000-0000-0000-000000000654"
    await phone_api._run_background_research(call_id, "unknown.example", fake_manager)

    assert fake_session.metadata["research_skipped"] is True
    assert fake_manager.skipped == call_id
    assert fake_manager.injected is None
