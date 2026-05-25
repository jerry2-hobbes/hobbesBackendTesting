from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from organizations.custom_domain_service import CustomDomainService

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("demo.acme.com", "demo.acme.com"),
        (" Demo.Acme.com. ", "demo.acme.com"),
        ("xn--bcher-kva.example", "xn--bcher-kva.example"),
    ],
)
def test_normalize_domain_accepts_valid_fqdn(raw: str, expected: str):
    assert CustomDomainService.normalize_domain(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "https://demo.acme.com",
        "demo.acme.com/path",
        "demo.acme.com?query=1",
        "demo.acme.com#fragment",
        "demo.acme.com:443",
        "localhost",
        "bad domain.com",
    ],
)
def test_normalize_domain_rejects_invalid_values(raw: str):
    with pytest.raises(ValueError):
        CustomDomainService.normalize_domain(raw)


def test_extract_status_details_maps_active():
    status, raw_status, failure_reason = CustomDomainService._extract_status_details(
        {
            "status": "active",
            "ssl": {"status": "active"},
            "verification_errors": [],
        }
    )

    assert status == "active"
    assert raw_status == "active"
    assert failure_reason is None


def test_extract_status_details_maps_failed_with_reason():
    status, raw_status, failure_reason = CustomDomainService._extract_status_details(
        {
            "status": "pending_initial_verification",
            "ssl": {"status": "pending_validation"},
            "verification_errors": ["CNAME does not point to the fallback origin"],
        }
    )

    assert status == "failed"
    assert raw_status == "pending_initial_verification"
    assert "CNAME does not point" in (failure_reason or "")


@pytest.mark.asyncio
async def test_refresh_from_cloudflare_refreshes_model_after_flush(monkeypatch):
    session = SimpleNamespace(
        flush=AsyncMock(),
        refresh=AsyncMock(),
    )
    service = CustomDomainService(session)
    custom_domain = SimpleNamespace(
        cloudflare_hostname_id="hostname-id",
        status="pending",
        cloudflare_status="pending",
        failure_reason=None,
        last_checked_at=None,
    )

    async def _fake_get_custom_hostname(self, custom_hostname_id):
        assert custom_hostname_id == "hostname-id"
        return {
            "status": "active",
            "ssl": {"status": "active"},
            "verification_errors": [],
        }

    monkeypatch.setattr(
        "services.cloudflare_custom_hostname_service.load_cloudflare_custom_hostname_config",
        lambda: SimpleNamespace(
            zone_id="zone-id",
            api_token="api-token",
            fallback_origin="custom.hihobbes.com",
            legacy_demo_base_url="https://demo.hihobbes.com",
        ),
    )
    monkeypatch.setattr(
        "organizations.custom_domain_service.CloudflareCustomHostnameService.get_custom_hostname",
        _fake_get_custom_hostname,
    )

    await service._refresh_from_cloudflare(custom_domain)

    session.flush.assert_awaited_once()
    session.refresh.assert_awaited_once_with(custom_domain)
    assert custom_domain.status == "active"
