import pytest

import email_checker.service as service


class _FakeResolver:
    def __init__(self, responses):
        self._responses = responses

    async def resolve(self, domain: str, record_type: str):
        value = self._responses.get((domain, record_type))
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise RuntimeError(f"No fake DNS response for {(domain, record_type)}")
        return value


@pytest.mark.asyncio
async def test_validate_email_invalid_domain_stays_unknown(monkeypatch):
    async def fake_free_providers():
        return {"gmail.com"}

    monkeypatch.setattr(service, "_load_free_providers", fake_free_providers)
    monkeypatch.setattr(
        service,
        "_build_dns_resolver",
        lambda: _FakeResolver(
            {
                ("nonexistent-domain.example", "MX"): RuntimeError("NXDOMAIN"),
                ("nonexistent-domain.example", "A"): RuntimeError("NXDOMAIN"),
            }
        ),
    )

    result = await service.validate_email("user@nonexistent-domain.example")

    assert result.valid is False
    assert result.domain_valid is False
    assert result.provider_type == "unknown"
    assert result.is_personal is False
    assert result.is_corporate is False
    assert result.message == "Domain has no MX or A records"


@pytest.mark.asyncio
async def test_validate_email_personal_provider_from_downloaded_list(monkeypatch):
    async def fake_free_providers():
        return {"yahoo.co.jp"}

    monkeypatch.setattr(service, "_load_free_providers", fake_free_providers)
    monkeypatch.setattr(
        service,
        "_build_dns_resolver",
        lambda: _FakeResolver(
            {
                ("yahoo.co.jp", "MX"): RuntimeError("No MX"),
                ("yahoo.co.jp", "A"): ["127.0.0.1"],
            }
        ),
    )

    result = await service.validate_email("user@yahoo.co.jp")

    assert result.valid is True
    assert result.domain_valid is True
    assert result.provider_type == "personal"
    assert result.is_personal is True
    assert result.is_corporate is False


@pytest.mark.asyncio
async def test_load_free_providers_uses_fallback_on_source_failures(monkeypatch):
    monkeypatch.setattr(service, "_free_providers", None)
    monkeypatch.setattr(service, "_free_providers_loaded_at", 0.0)
    monkeypatch.setattr(service, "_free_providers_load_succeeded", False)
    monkeypatch.setattr(service, "FREE_PROVIDER_URLS", ("https://example.invalid/list",))

    async def fail_download(_client, _url):
        raise RuntimeError("source unavailable")

    monkeypatch.setattr(service, "_download_provider_domains", fail_download)

    providers = await service._load_free_providers()

    assert providers == service.FALLBACK_FREE_PROVIDERS
    assert "proton.me" in providers
    assert service._free_providers_load_succeeded is False
