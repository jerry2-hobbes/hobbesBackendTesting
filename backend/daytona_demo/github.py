"""GitHub App helpers for repo-backed Daytona demos."""

from __future__ import annotations

import base64
import logging
import os
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from jose import jwt
from jose.exceptions import JWTError


logger = logging.getLogger(__name__)


class GitHubAppError(RuntimeError):
    """Raised when GitHub App credentials or API calls fail."""


@dataclass(slots=True)
class GitHubInstallationToken:
    token: str
    expires_at: str | None = None


class GitHubAppService:
    """Minimal GitHub App client for short-lived clone access."""

    def __init__(
        self,
        *,
        app_id: str | None = None,
        app_slug: str | None = None,
        private_key: str | None = None,
        api_base_url: str | None = None,
        install_url: str | None = None,
        state_secret: str | None = None,
    ) -> None:
        self.app_id = (app_id or os.getenv("GITHUB_APP_ID") or "").strip()
        self.app_slug = (app_slug or os.getenv("GITHUB_APP_SLUG") or "").strip()
        self.private_key = private_key if private_key is not None else self._private_key_from_env()
        self.api_base_url = (api_base_url or os.getenv("GITHUB_API_BASE_URL") or "https://api.github.com").rstrip("/")
        self.install_url = (install_url or os.getenv("GITHUB_APP_INSTALL_URL") or "").strip()
        self.state_secret = (
            state_secret
            if state_secret is not None
            else (os.getenv("GITHUB_APP_STATE_SECRET") or os.getenv("JWT_SECRET_KEY") or "")
        ).strip()

    @staticmethod
    def _private_key_from_env() -> str:
        encoded = os.getenv("GITHUB_APP_PRIVATE_KEY_BASE64")
        if encoded:
            try:
                return base64.b64decode(encoded).decode("utf-8")
            except Exception:
                logger.warning(
                    "GITHUB_APP_PRIVATE_KEY_BASE64 is not valid base64 PEM data — "
                    "GitHub App features will be unavailable. "
                    "Update the secret in AWS Secrets Manager with the real value."
                )
                return ""

        raw = os.getenv("GITHUB_APP_PRIVATE_KEY") or ""
        return raw.replace("\\n", "\n").strip()

    def is_configured(self) -> bool:
        return bool(self.app_id and self.private_key)

    def has_install_url(self) -> bool:
        return bool(self.install_url or self.app_slug)

    def sign_install_state(
        self,
        *,
        organization_id: str,
        redirect_path: str | None = None,
        expires_in_seconds: int = 15 * 60,
    ) -> str | None:
        if not self.state_secret:
            return None
        now = int(time.time())
        payload: dict[str, Any] = {
            "organization_id": organization_id,
            "iat": now,
            "exp": now + expires_in_seconds,
        }
        if redirect_path:
            payload["redirect_path"] = redirect_path
        return jwt.encode(payload, self.state_secret, algorithm="HS256")

    def verify_install_state(self, state: str | None) -> dict[str, Any] | None:
        if not state:
            return None
        if not self.state_secret:
            raise GitHubAppError("GitHub App state validation is not configured.")
        try:
            payload = jwt.decode(state, self.state_secret, algorithms=["HS256"])
        except JWTError as exc:
            raise GitHubAppError("GitHub App installation state is invalid or expired.") from exc
        if not payload.get("organization_id"):
            raise GitHubAppError("GitHub App installation state is missing organization_id.")
        return payload

    def build_install_url(
        self,
        *,
        organization_id: str,
        redirect_path: str | None = None,
    ) -> dict[str, str | None]:
        if self.install_url:
            base_url = self.install_url
        elif self.app_slug:
            base_url = f"https://github.com/apps/{quote(self.app_slug, safe='')}/installations/new"
        else:
            raise GitHubAppError("GITHUB_APP_SLUG or GITHUB_APP_INSTALL_URL is required to build an install URL.")

        state = self.sign_install_state(
            organization_id=organization_id,
            redirect_path=redirect_path,
        )
        if not state:
            return {"url": base_url, "state": None}

        separator = "&" if "?" in base_url else "?"
        return {"url": f"{base_url}{separator}{urlencode({'state': state})}", "state": state}

    def _app_jwt(self) -> str:
        if not self.is_configured():
            raise GitHubAppError("GitHub App credentials are not configured.")
        now = int(time.time())
        payload = {
            "iat": now - 60,
            "exp": now + 9 * 60,
            "iss": self.app_id,
        }
        return jwt.encode(payload, self.private_key, algorithm="RS256")

    async def get_installation(self, installation_id: str | int) -> dict[str, Any]:
        payload = await self._request(
            "GET",
            f"/app/installations/{installation_id}",
            bearer_token=self._app_jwt(),
        )
        return self._installation_summary(payload)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        bearer_token: str,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {bearer_token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.request(
                    method,
                    f"{self.api_base_url}{path}",
                    headers=headers,
                    json=json_body,
                    params=params,
                )
                response.raise_for_status()
                return response.json()
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:500]
            raise GitHubAppError(f"GitHub API returned {exc.response.status_code}: {detail}") from exc
        except httpx.HTTPError as exc:
            raise GitHubAppError(f"GitHub API request failed: {exc}") from exc

    async def create_installation_access_token(
        self,
        installation_id: str | int,
        *,
        repository_ids: list[int] | None = None,
    ) -> GitHubInstallationToken:
        body: dict[str, Any] = {}
        if repository_ids:
            body["repository_ids"] = repository_ids
        payload = await self._request(
            "POST",
            f"/app/installations/{installation_id}/access_tokens",
            bearer_token=self._app_jwt(),
            json_body=body,
        )
        token = str(payload.get("token") or "")
        if not token:
            raise GitHubAppError("GitHub installation token response did not include a token.")
        return GitHubInstallationToken(token=token, expires_at=payload.get("expires_at"))

    async def list_installation_repositories(
        self,
        installation_id: str | int,
        *,
        page: int = 1,
        per_page: int = 100,
    ) -> dict[str, Any]:
        token = await self.create_installation_access_token(installation_id)
        payload = await self._request(
            "GET",
            "/installation/repositories",
            bearer_token=token.token,
            params={"page": page, "per_page": per_page},
        )
        return {
            "total_count": int(payload.get("total_count") or 0),
            "repositories": [
                self._repository_summary(repo)
                for repo in payload.get("repositories", [])
                if isinstance(repo, dict)
            ],
        }

    async def fetch_repository_setup_files(
        self,
        *,
        installation_id: str | int,
        repo_full_name: str,
        ref: str | None = None,
        max_files: int = 80,
    ) -> dict[str, str]:
        token = await self.create_installation_access_token(installation_id)
        owner, repo = self._split_repo_full_name(repo_full_name)
        repo_path = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
        repo_payload = await self._request(
            "GET",
            repo_path,
            bearer_token=token.token,
        )
        tree_ref = ref or str(repo_payload.get("default_branch") or "main")
        tree_payload = await self._request(
            "GET",
            f"{repo_path}/git/trees/{quote(tree_ref, safe='')}",
            bearer_token=token.token,
            params={"recursive": "1"},
        )
        paths = [
            str(item.get("path"))
            for item in tree_payload.get("tree", [])
            if isinstance(item, dict)
            and item.get("type") == "blob"
            and item.get("path")
            and self._is_setup_file_path(str(item["path"]))
        ][:max_files]

        files: dict[str, str] = {}
        for path in paths:
            content_payload = await self._request(
                "GET",
                f"{repo_path}/contents/{quote(path, safe='/')}",
                bearer_token=token.token,
                params={"ref": tree_ref},
            )
            if content_payload.get("encoding") != "base64" or not content_payload.get("content"):
                continue
            try:
                files[path] = base64.b64decode(str(content_payload["content"])).decode("utf-8")
            except Exception:
                continue
        return files

    @staticmethod
    def _repository_summary(repo: dict[str, Any]) -> dict[str, Any]:
        owner = repo.get("owner") if isinstance(repo.get("owner"), dict) else {}
        return {
            "id": str(repo.get("id")) if repo.get("id") is not None else None,
            "full_name": repo.get("full_name"),
            "name": repo.get("name"),
            "owner": owner.get("login"),
            "private": bool(repo.get("private")),
            "default_branch": repo.get("default_branch"),
            "html_url": repo.get("html_url"),
            "clone_url": repo.get("clone_url"),
            "updated_at": repo.get("updated_at"),
        }

    @staticmethod
    def _installation_summary(installation: dict[str, Any]) -> dict[str, Any]:
        account = installation.get("account") if isinstance(installation.get("account"), dict) else {}
        return {
            "installation_id": str(installation.get("id")) if installation.get("id") is not None else None,
            "account_login": account.get("login"),
            "account_type": account.get("type"),
            "account_id": str(account.get("id")) if account.get("id") is not None else None,
            "repository_selection": installation.get("repository_selection"),
            "permissions": installation.get("permissions") if isinstance(installation.get("permissions"), dict) else {},
            "metadata": {
                "target_type": installation.get("target_type"),
                "app_id": str(installation.get("app_id")) if installation.get("app_id") is not None else None,
                "app_slug": installation.get("app_slug"),
                "html_url": installation.get("html_url"),
                "created_at": installation.get("created_at"),
                "updated_at": installation.get("updated_at"),
                "suspended_at": installation.get("suspended_at"),
            },
        }

    @staticmethod
    def _split_repo_full_name(repo_full_name: str) -> tuple[str, str]:
        parts = repo_full_name.strip().split("/", 1)
        if len(parts) != 2 or not all(parts):
            raise GitHubAppError("repo_full_name must use the owner/repo format.")
        return parts[0], parts[1]

    @staticmethod
    def _is_setup_file_path(path: str) -> bool:
        filename = path.rsplit("/", 1)[-1]
        if filename in {
            "hobbes.config.ts",
            "package.json",
            "package-lock.json",
            "npm-shrinkwrap.json",
            "pnpm-lock.yaml",
            "yarn.lock",
            "schema.prisma",
        }:
            return True
        return path.endswith("/prisma/schema.prisma")

    async def clone_auth_for_repository(
        self,
        *,
        installation_id: str | int,
        repository_id: str | int | None,
    ) -> dict[str, str]:
        repository_ids: list[int] | None = None
        if repository_id is not None:
            try:
                repository_ids = [int(repository_id)]
            except (TypeError, ValueError):
                repository_ids = None
        token = await self.create_installation_access_token(
            installation_id,
            repository_ids=repository_ids,
        )
        return {
            "type": "github_token",
            "token": token.token,
            "username": "x-access-token",
        }

    async def create_installation_clone_token(
        self,
        installation_id: str | int,
        *,
        repository_ids: list[int] | None = None,
        required_repositories: list[str] | None = None,
    ) -> GitHubInstallationToken:
        token = await self.create_installation_access_token(
            installation_id,
            repository_ids=repository_ids,
        )
        for repo_full_name in required_repositories or []:
            owner, repo = self._split_repo_full_name(repo_full_name)
            try:
                await self._request(
                    "GET",
                    f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}",
                    bearer_token=token.token,
                )
            except GitHubAppError as exc:
                raise GitHubAppError(
                    "GitHub App installation does not have read access to "
                    f"{repo_full_name}. Update the installation repository selection "
                    "or set DAYTONA_HOBBES_GITHUB_TOKEN."
                ) from exc
        return token


github_app_service = GitHubAppService()
