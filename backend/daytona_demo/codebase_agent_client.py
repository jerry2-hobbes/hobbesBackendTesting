"""Client for codebase-agent repair workflows."""

from __future__ import annotations

import os
from typing import Any

import httpx


class CodebaseAgentClientNotConfigured(RuntimeError):
    """Raised when the codebase-agent API base URL is not configured."""


class CodebaseAgentClientError(RuntimeError):
    """Raised when the codebase-agent API rejects or fails a request."""


class CodebaseAgentClient:
    """HTTP client for agentic repo-demo repair actions.

    The repair service currently lives near the code-indexing runtime, so the
    client falls back to CODE_INDEXING_API_* env vars for local/dev setups.
    Dedicated CODEBASE_AGENT_API_* env vars can split it out later.
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout_seconds: float | None = None,
        repair_path: str | None = None,
    ) -> None:
        self.base_url = (
            base_url
            or os.getenv("CODEBASE_AGENT_API_BASE_URL")
            or os.getenv("CODE_INDEXING_API_BASE_URL")
            or ""
        ).rstrip("/")
        self.api_key = (
            api_key
            or os.getenv("CODEBASE_AGENT_API_KEY")
            or os.getenv("CODE_INDEXING_API_KEY")
            or ""
        ).strip()
        self.api_key_header = (
            os.getenv("CODEBASE_AGENT_API_KEY_HEADER")
            or "X-Hobbes-Code-Indexing-Key"
        ).strip()
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else float(os.getenv("CODEBASE_AGENT_REPAIR_TIMEOUT_SECONDS", "300"))
        )
        self.repair_path = (
            repair_path
            or os.getenv("CODEBASE_AGENT_RECIPE_REPAIR_PATH")
            or "/recipe-candidates/repair"
        )

    def _url(self, path: str) -> str:
        if not self.base_url:
            raise CodebaseAgentClientNotConfigured("CODEBASE_AGENT_API_BASE_URL is not configured.")
        return f"{self.base_url}{path}"

    def _headers(self) -> dict[str, str] | None:
        if not self.api_key:
            return None
        return {self.api_key_header: self.api_key}

    async def repair_recipe_candidate(
        self,
        *,
        repair_bundle: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    self._url(self.repair_path),
                    headers=self._headers(),
                    json={
                        "repair_bundle": repair_bundle,
                        "metadata": metadata or {},
                    },
                )
        except CodebaseAgentClientNotConfigured:
            raise
        except httpx.HTTPError as exc:
            raise CodebaseAgentClientError(f"Codebase-agent repair request failed: {exc}") from exc

        if response.status_code >= 400:
            detail: Any
            try:
                detail = response.json()
            except ValueError:
                detail = response.text
            raise CodebaseAgentClientError(
                f"Codebase-agent repair returned {response.status_code}: {detail}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise CodebaseAgentClientError("Codebase-agent repair returned non-JSON response.") from exc
        if not isinstance(data, dict):
            raise CodebaseAgentClientError("Codebase-agent repair returned an unexpected response.")
        return data
