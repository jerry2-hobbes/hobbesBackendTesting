"""
Cloudflare for SaaS client for customer-owned hostnames.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Optional

import httpx


class CloudflareCustomHostnameError(RuntimeError):
    """Raised when the Cloudflare custom-hostname API returns an error."""


@dataclass(frozen=True)
class CloudflareCustomHostnameConfig:
    zone_id: str
    api_token: str
    fallback_origin: str
    legacy_demo_base_url: str


def load_cloudflare_custom_hostname_config() -> CloudflareCustomHostnameConfig:
    zone_id = (os.getenv("CLOUDFLARE_SAAS_ZONE_ID") or "").strip()
    api_token = (os.getenv("CLOUDFLARE_SAAS_API_TOKEN") or "").strip()
    fallback_origin = (os.getenv("CLOUDFLARE_SAAS_FALLBACK_ORIGIN") or "").strip().rstrip(".")
    legacy_demo_base_url = (os.getenv("DEMO_BASE_URL") or "https://demo.hihobbes.com").strip().rstrip("/")

    missing = [
        name
        for name, value in (
            ("CLOUDFLARE_SAAS_ZONE_ID", zone_id),
            ("CLOUDFLARE_SAAS_API_TOKEN", api_token),
            ("CLOUDFLARE_SAAS_FALLBACK_ORIGIN", fallback_origin),
        )
        if not value
    ]
    if missing:
        raise CloudflareCustomHostnameError(
            f"Custom domains are unavailable because required configuration is missing: {', '.join(missing)}"
        )

    return CloudflareCustomHostnameConfig(
        zone_id=zone_id,
        api_token=api_token,
        fallback_origin=fallback_origin.lower(),
        legacy_demo_base_url=legacy_demo_base_url,
    )


class CloudflareCustomHostnameService:
    """Thin async client around Cloudflare's custom-hostname endpoints."""

    def __init__(self, config: Optional[CloudflareCustomHostnameConfig] = None):
        self.config = config or load_cloudflare_custom_hostname_config()

    async def create_custom_hostname(self, hostname: str) -> dict[str, Any]:
        payload = {
            "hostname": hostname,
            "ssl": {
                "method": "http",
                "type": "dv",
            },
        }
        return await self._request(
            "POST",
            f"/zones/{self.config.zone_id}/custom_hostnames",
            json=payload,
        )

    async def get_custom_hostname(self, custom_hostname_id: str) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"/zones/{self.config.zone_id}/custom_hostnames/{custom_hostname_id}",
        )

    async def delete_custom_hostname(self, custom_hostname_id: str) -> None:
        await self._request(
            "DELETE",
            f"/zones/{self.config.zone_id}/custom_hostnames/{custom_hostname_id}",
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        url = f"https://api.cloudflare.com/client/v4{path}"
        headers = {
            "Authorization": f"Bearer {self.config.api_token}",
            "Content-Type": "application/json",
        }

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                response = await client.request(method, url, headers=headers, json=json)
        except httpx.TimeoutException as exc:
            raise CloudflareCustomHostnameError("Timed out while contacting Cloudflare") from exc
        except httpx.HTTPError as exc:
            raise CloudflareCustomHostnameError(
                f"Cloudflare custom hostname request failed: {exc}"
            ) from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise CloudflareCustomHostnameError(
                f"Cloudflare custom hostname request failed with a non-JSON response ({response.status_code})"
            ) from exc

        if not response.is_success or not payload.get("success", False):
            errors = payload.get("errors") or []
            detail = "; ".join(
                error.get("message") or str(error)
                for error in errors
                if isinstance(error, dict)
            ) or payload.get("message") or f"HTTP {response.status_code}"
            raise CloudflareCustomHostnameError(detail)

        result = payload.get("result")
        if not isinstance(result, dict):
            raise CloudflareCustomHostnameError("Cloudflare custom hostname response was missing a result payload")
        return result
