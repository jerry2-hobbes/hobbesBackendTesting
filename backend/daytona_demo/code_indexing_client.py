"""Client for the code indexing runtime service."""

from __future__ import annotations

import os
from typing import Any

import httpx


class CodeIndexingClientNotConfigured(RuntimeError):
    """Raised when the code indexing API base URL is not configured."""


class CodeIndexingClientError(RuntimeError):
    """Raised when the code indexing API rejects or fails a request."""


class CodeIndexingClient:
    """Small HTTP client for submitting repo indexing jobs.

    HobbesBackend remains the control plane and source of truth for org access,
    GitHub installations, and demo recipes. The code indexing service owns the
    indexing runtime and persistence for manifests/chunks/search.
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self.base_url = (base_url or os.getenv("CODE_INDEXING_API_BASE_URL") or "").rstrip("/")
        self.api_key = (api_key or os.getenv("CODE_INDEXING_API_KEY") or "").strip()
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else float(os.getenv("CODE_INDEXING_API_TIMEOUT_SECONDS", "15"))
        )
        self.recipe_candidate_timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else float(os.getenv("CODE_INDEXING_API_RECIPE_CANDIDATE_TIMEOUT_SECONDS", "180"))
        )

    def _url(self, path: str) -> str:
        if not self.base_url:
            raise CodeIndexingClientNotConfigured("CODE_INDEXING_API_BASE_URL is not configured.")
        return f"{self.base_url}{path}"

    def _headers(self) -> dict[str, str] | None:
        if not self.api_key:
            return None
        return {"X-Hobbes-Code-Indexing-Key": self.api_key}

    async def _json_request(
        self,
        method: str,
        path: str,
        *,
        timeout_seconds: float | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds if timeout_seconds is None else timeout_seconds
            ) as client:
                response = await client.request(
                    method,
                    self._url(path),
                    headers=self._headers(),
                    **kwargs,
                )
        except CodeIndexingClientNotConfigured:
            raise
        except httpx.HTTPError as exc:
            raise CodeIndexingClientError(f"Code indexing API request failed: {exc}") from exc

        if response.status_code >= 400:
            detail: Any
            try:
                detail = response.json()
            except ValueError:
                detail = response.text
            raise CodeIndexingClientError(
                f"Code indexing API returned {response.status_code}: {detail}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise CodeIndexingClientError("Code indexing API returned non-JSON response.") from exc
        if not isinstance(data, dict):
            raise CodeIndexingClientError("Code indexing API returned an unexpected response.")
        return data

    async def create_repo_index_job(
        self,
        *,
        repo_url: str,
        requested_by: str | None,
        trigger: str,
        target_ref: str | None,
        provider: str | None = None,
        default_branch: str | None = None,
        installation_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = {
            "repo_url": repo_url,
            "provider": provider,
            "default_branch": default_branch,
            "installation_id": installation_id,
            "requested_by": requested_by,
            "trigger": trigger,
            "target_ref": target_ref or "HEAD",
            "metadata": metadata or {},
        }
        return await self._json_request("POST", "/repo-index-jobs", json=payload)

    async def get_repo_index_job(self, job_id: str) -> dict[str, Any]:
        return await self._json_request("GET", f"/repo-index-jobs/{job_id}")

    async def create_recipe_candidate(
        self,
        *,
        repo_index_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self._json_request(
            "POST",
            f"/repo-indexes/{repo_index_id}/recipe-candidate",
            timeout_seconds=self.recipe_candidate_timeout_seconds,
            json={"metadata": metadata or {}},
        )
