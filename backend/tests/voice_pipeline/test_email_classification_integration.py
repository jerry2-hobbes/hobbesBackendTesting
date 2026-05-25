import asyncio
import datetime as dt

import pytest

pytest.importorskip("pipecat", reason="pipecat is an optional voice dependency")

from fastapi import HTTPException

from email_checker.schemas import EmailCheckResponse
from voice_pipeline.core.models import PhoneCallStartRequest, PhoneCallStartResponse
import voice_pipeline.api as phone_api


class _FakeRequest:
    def url_for(self, _name: str) -> str:
        return "http://testserver/browser-stream"


class _FakeRedis:
    is_connected = False


class _FakeAgentManager:
    def __init__(self):
        self.payload_seen: PhoneCallStartRequest | None = None

    async def start_call(self, payload: PhoneCallStartRequest) -> PhoneCallStartResponse:
        self.payload_seen = payload
        return PhoneCallStartResponse(
            call_id="00000000-0000-0000-0000-000000000001",
            expires_at=dt.datetime.now(dt.timezone.utc),
        )


@pytest.mark.asyncio
async def test_start_browser_call_sets_research_metadata_for_corporate_email(monkeypatch):
    monkeypatch.setattr("services.redis_service.get_redis", lambda: _FakeRedis())
    monkeypatch.setattr(phone_api.GeoLocationService, "extract_client_ip", lambda _request: "127.0.0.1")

    async def fake_geo_lookup(_ip):
        return (None, None, None)

    monkeypatch.setattr(phone_api.GeoLocationService, "get_location_from_ip", fake_geo_lookup)

    async def fake_validate_email(_email: str) -> EmailCheckResponse:
        return EmailCheckResponse(
            email="user@openai.com",
            valid=True,
            syntax_valid=True,
            domain_valid=True,
            mx_records_found=True,
            provider_name="Openai.com",
            provider_type="corporate",
            is_disposable=False,
            is_corporate=True,
            is_personal=False,
            corporate_domain=None,
            message="Corporate email detected",
        )

    async def fake_background_research(_call_id, _domain, _agent_manager):
        return None

    monkeypatch.setattr("email_checker.service.validate_email", fake_validate_email)
    monkeypatch.setattr(phone_api, "_run_background_research", fake_background_research)

    manager = _FakeAgentManager()
    payload = PhoneCallStartRequest(email="user@openai.com")
    response = await phone_api.start_browser_call(_FakeRequest(), payload, manager)

    assert response.research_pending is True
    assert response.browser_stream_websocket_url is not None
    assert response.browser_stream_websocket_url.startswith("ws://")
    assert manager.payload_seen is not None
    assert manager.payload_seen.metadata["research_pending"] is True
    assert manager.payload_seen.metadata["research_domain"] == "openai.com"


@pytest.mark.asyncio
async def test_start_browser_call_skips_research_when_classification_times_out(monkeypatch):
    monkeypatch.setattr("services.redis_service.get_redis", lambda: _FakeRedis())
    monkeypatch.setattr(phone_api.GeoLocationService, "extract_client_ip", lambda _request: "127.0.0.1")

    async def fake_geo_lookup(_ip):
        return (None, None, None)

    monkeypatch.setattr(phone_api.GeoLocationService, "get_location_from_ip", fake_geo_lookup)
    monkeypatch.setattr(phone_api, "EMAIL_CLASSIFICATION_TIMEOUT_SECONDS", 0.01)

    async def slow_validate_email(_email: str):
        await asyncio.sleep(0.1)
        return None

    monkeypatch.setattr("email_checker.service.validate_email", slow_validate_email)

    manager = _FakeAgentManager()
    payload = PhoneCallStartRequest(email="user@openai.com")
    response = await phone_api.start_browser_call(_FakeRequest(), payload, manager)

    assert response.research_pending is False
    assert manager.payload_seen is not None
    assert "research_pending" not in manager.payload_seen.metadata
    assert "research_domain" not in manager.payload_seen.metadata


@pytest.mark.asyncio
async def test_start_browser_call_blocks_fake_email_before_call_creation(monkeypatch):
    monkeypatch.setattr("services.redis_service.get_redis", lambda: _FakeRedis())
    monkeypatch.setattr(phone_api.GeoLocationService, "extract_client_ip", lambda _request: "127.0.0.1")

    async def fake_geo_lookup(_ip):
        return (None, None, None)

    monkeypatch.setattr(phone_api.GeoLocationService, "get_location_from_ip", fake_geo_lookup)

    async def fake_validate_email(_email: str) -> EmailCheckResponse:
        return EmailCheckResponse(
            email="fake@totallyfake.example",
            valid=False,
            syntax_valid=True,
            domain_valid=False,
            mx_records_found=False,
            provider_name="totallyfake.example",
            provider_type="unknown",
            is_disposable=False,
            is_corporate=False,
            is_personal=False,
            corporate_domain=None,
            message="Domain has no MX or A records",
        )

    monkeypatch.setattr("email_checker.service.validate_email", fake_validate_email)

    manager = _FakeAgentManager()
    payload = PhoneCallStartRequest(email="fake@totallyfake.example")

    with pytest.raises(HTTPException) as exc_info:
        await phone_api.start_browser_call(_FakeRequest(), payload, manager)

    assert exc_info.value.status_code == 422
    assert "invalid or disposable" in str(exc_info.value.detail)
    assert manager.payload_seen is None
