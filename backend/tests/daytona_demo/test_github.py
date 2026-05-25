from __future__ import annotations

from typing import Any

import pytest

from daytona_demo.github import GitHubAppError, GitHubAppService


class FakeGitHubAppService(GitHubAppService):
    def __init__(self) -> None:
        super().__init__(
            app_id="123",
            app_slug="hobbes-demo",
            private_key="private-key",
            api_base_url="https://api.github.test",
            state_secret="state-secret",
        )
        self.calls: list[dict[str, Any]] = []

    def _app_jwt(self) -> str:
        return "app-jwt"

    async def _request(
        self,
        method: str,
        path: str,
        *,
        bearer_token: str,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "method": method,
                "path": path,
                "bearer_token": bearer_token,
                "json_body": json_body,
                "params": params,
            }
        )
        if path.endswith("/access_tokens"):
            return {"token": "installation-token", "expires_at": "2026-04-28T23:00:00Z"}
        if path == "/app/installations/789":
            return {
                "id": 789,
                "app_id": 123,
                "app_slug": "hobbes-demo",
                "target_type": "Organization",
                "repository_selection": "selected",
                "permissions": {"contents": "read", "metadata": "read"},
                "html_url": "https://github.com/organizations/acme/settings/installations/789",
                "created_at": "2026-04-28T21:00:00Z",
                "updated_at": "2026-04-28T22:00:00Z",
                "suspended_at": None,
                "account": {
                    "id": 42,
                    "login": "acme",
                    "type": "Organization",
                },
            }
        if path == "/installation/repositories":
            return {
                "total_count": 1,
                "repositories": [
                    {
                        "id": 456,
                        "full_name": "acme/demo",
                        "name": "demo",
                        "private": True,
                        "default_branch": "main",
                        "html_url": "https://github.com/acme/demo",
                        "clone_url": "https://github.com/acme/demo.git",
                        "updated_at": "2026-04-28T22:00:00Z",
                        "owner": {"login": "acme"},
                    }
                ],
            }
        if path == "/repos/acme/demo":
            return {"default_branch": "main"}
        if path == "/repos/HiHobbes/hobbesBackend":
            return {"full_name": "HiHobbes/hobbesBackend"}
        if path == "/repos/HiHobbes/hobbesPlatform":
            return {"full_name": "HiHobbes/hobbesPlatform"}
        if path == "/repos/acme/demo/git/trees/main":
            return {
                "tree": [
                    {"path": "package.json", "type": "blob"},
                    {"path": "apps/web/package.json", "type": "blob"},
                    {"path": "apps/api/prisma/schema.prisma", "type": "blob"},
                    {"path": "README.md", "type": "blob"},
                ]
            }
        if path == "/repos/acme/demo/contents/package.json":
            return {"encoding": "base64", "content": "eyJuYW1lIjogImRlbW8ifQ=="}
        if path == "/repos/acme/demo/contents/apps/web/package.json":
            return {"encoding": "base64", "content": "eyJkZXBlbmRlbmNpZXMiOiB7InJlYWN0IjogIjE4In19"}
        if path == "/repos/acme/demo/contents/apps/api/prisma/schema.prisma":
            return {"encoding": "base64", "content": "ZGF0YXNvdXJjZSBkYiB7fQ=="}
        raise AssertionError(f"unexpected request path {path}")


@pytest.mark.asyncio
async def test_list_installation_repositories_uses_installation_token() -> None:
    service = FakeGitHubAppService()

    result = await service.list_installation_repositories("789", page=2, per_page=50)

    assert service.calls[0]["method"] == "POST"
    assert service.calls[0]["path"] == "/app/installations/789/access_tokens"
    assert service.calls[0]["bearer_token"] == "app-jwt"
    assert service.calls[1]["method"] == "GET"
    assert service.calls[1]["path"] == "/installation/repositories"
    assert service.calls[1]["bearer_token"] == "installation-token"
    assert service.calls[1]["params"] == {"page": 2, "per_page": 50}
    assert result["total_count"] == 1
    assert result["repositories"][0]["id"] == "456"
    assert result["repositories"][0]["full_name"] == "acme/demo"
    assert result["repositories"][0]["owner"] == "acme"


@pytest.mark.asyncio
async def test_clone_auth_scopes_numeric_repository_id() -> None:
    service = FakeGitHubAppService()

    auth = await service.clone_auth_for_repository(
        installation_id="789",
        repository_id="456",
    )

    assert auth == {
        "type": "github_token",
        "token": "installation-token",
        "username": "x-access-token",
    }
    assert service.calls[0]["json_body"] == {"repository_ids": [456]}


@pytest.mark.asyncio
async def test_create_installation_clone_token_validates_required_repositories() -> None:
    service = FakeGitHubAppService()

    token = await service.create_installation_clone_token(
        "789",
        required_repositories=["HiHobbes/hobbesBackend", "HiHobbes/hobbesPlatform"],
    )

    assert token.token == "installation-token"
    assert [call["path"] for call in service.calls] == [
        "/app/installations/789/access_tokens",
        "/repos/HiHobbes/hobbesBackend",
        "/repos/HiHobbes/hobbesPlatform",
    ]


def test_github_app_service_requires_credentials() -> None:
    service = GitHubAppService(app_id="", private_key="")

    assert service.is_configured() is False
    with pytest.raises(GitHubAppError):
        service._app_jwt()


def test_build_install_url_signs_state() -> None:
    service = FakeGitHubAppService()

    install = service.build_install_url(
        organization_id="org-123",
        redirect_path="/settings/repo-demos/github/callback",
    )
    payload = service.verify_install_state(install["state"])

    assert install["url"].startswith("https://github.com/apps/hobbes-demo/installations/new?state=")
    assert payload is not None
    assert payload["organization_id"] == "org-123"
    assert payload["redirect_path"] == "/settings/repo-demos/github/callback"


@pytest.mark.asyncio
async def test_get_installation_summarizes_metadata() -> None:
    service = FakeGitHubAppService()

    installation = await service.get_installation("789")

    assert service.calls[0]["method"] == "GET"
    assert service.calls[0]["path"] == "/app/installations/789"
    assert service.calls[0]["bearer_token"] == "app-jwt"
    assert installation["installation_id"] == "789"
    assert installation["account_login"] == "acme"
    assert installation["account_type"] == "Organization"
    assert installation["account_id"] == "42"
    assert installation["repository_selection"] == "selected"
    assert installation["permissions"]["contents"] == "read"


@pytest.mark.asyncio
async def test_fetch_repository_setup_files_filters_and_decodes_contents() -> None:
    service = FakeGitHubAppService()

    files = await service.fetch_repository_setup_files(
        installation_id="789",
        repo_full_name="acme/demo",
    )

    assert files["package.json"] == '{"name": "demo"}'
    assert files["apps/web/package.json"] == '{"dependencies": {"react": "18"}}'
    assert files["apps/api/prisma/schema.prisma"] == "datasource db {}"
    assert "README.md" not in files
