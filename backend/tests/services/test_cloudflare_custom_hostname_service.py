from __future__ import annotations

import pytest
import httpx

from services.cloudflare_custom_hostname_service import (
    CloudflareCustomHostnameConfig,
    CloudflareCustomHostnameError,
    CloudflareCustomHostnameService,
)


pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_request_wraps_timeout_errors(monkeypatch):
    config = CloudflareCustomHostnameConfig(
        zone_id="zone-id",
        api_token="token",
        fallback_origin="custom.hihobbes.com",
        legacy_demo_base_url="https://demo.hihobbes.com",
    )
    service = CloudflareCustomHostnameService(config)

    async def _fake_request(self, method, url, headers=None, json=None):  # pragma: no cover - monkeypatched
        raise httpx.ReadTimeout("request timed out")

    monkeypatch.setattr(httpx.AsyncClient, "request", _fake_request)

    with pytest.raises(CloudflareCustomHostnameError, match="Timed out while contacting Cloudflare"):
        await service.get_custom_hostname("hostname-id")
