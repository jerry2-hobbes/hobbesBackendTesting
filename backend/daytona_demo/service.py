"""Daytona-backed app sandbox orchestration for demo MVPs."""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import json
import logging
import os
import shlex
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from .setup_agent import RepoDemoSetupAgent

logger = logging.getLogger(__name__)

WORKSPACE_DIR = "/workspace"
CLONED_REPO_DIR = f"{WORKSPACE_DIR}/app"
SERVER_LOG_PATH = "/tmp/hobbes-demo-server.log"

LABEL_KIND = "hobbes_kind"
LABEL_ORGANIZATION_ID = "hobbes_organization_id"
LABEL_PORT = "hobbes_port"
LABEL_PREVIEW_PORTS = "hobbes_preview_ports"
LABEL_ROOT_DIR = "hobbes_root_dir"
LABEL_REPO_HOST = "hobbes_repo_host"


class DaytonaSandboxError(RuntimeError):
    """Raised when Daytona sandbox setup or management fails."""


@dataclass(slots=True)
class DaytonaPreview:
    url: str
    expires_in_seconds: int
    service_name: str | None = None
    port: int | None = None


@dataclass(slots=True)
class DaytonaSandboxSummary:
    sandbox_id: str
    name: str | None
    state: str | None
    organization_id: str
    labels: dict[str, str]
    metadata: dict[str, Any]


class DaytonaSandboxLaunchError(DaytonaSandboxError):
    """Raised when launch fails after a Daytona sandbox exists."""

    def __init__(
        self,
        message: str,
        *,
        sandbox: DaytonaSandboxSummary | None = None,
        previews: list[DaytonaPreview] | None = None,
    ) -> None:
        super().__init__(message)
        self.sandbox = sandbox
        self.previews = previews or []


@dataclass(slots=True)
class DaytonaPreparedSnapshot:
    snapshot_name: str
    sandbox: DaytonaSandboxSummary
    metadata: dict[str, Any]


def _load_daytona_sdk() -> SimpleNamespace:
    try:
        from daytona import CreateSandboxFromImageParams, CreateSandboxFromSnapshotParams, Daytona, Image, Resources
    except ImportError as exc:
        raise RuntimeError(
            "Missing `daytona` dependency. Install backend dependencies that include the Daytona SDK."
        ) from exc

    return SimpleNamespace(
        Daytona=Daytona,
        CreateSandboxFromImageParams=CreateSandboxFromImageParams,
        CreateSandboxFromSnapshotParams=CreateSandboxFromSnapshotParams,
        Image=Image,
        Resources=Resources,
    )


class DaytonaSandboxService:
    """Thin async wrapper around the sync Daytona Python SDK."""

    def __init__(
        self,
        *,
        sdk_loader: Callable[[], SimpleNamespace] | None = None,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._sdk_loader = sdk_loader or _load_daytona_sdk
        self._client_factory = client_factory

    async def launch_from_repo(
        self,
        *,
        organization_id: str,
        repo_url: str,
        start_command: str,
        install_command: str | None = None,
        branch: str | None = None,
        root_dir: str | None = None,
        port: int = 3000,
        env_vars: dict[str, str] | None = None,
        name: str | None = None,
        base_image: str = "node:20-bookworm",
        auto_stop_interval_minutes: int = 60,
        auto_archive_interval_minutes: int = 24 * 60,
        auto_delete_interval_minutes: int = -1,
        preview_expires_in_seconds: int = 3600,
        public: bool = True,
        create_timeout_seconds: int = 300,
        install_timeout_seconds: int = 1800,
        startup_timeout_seconds: int = 180,
    ) -> tuple[DaytonaSandboxSummary, DaytonaPreview]:
        if not repo_url:
            raise DaytonaSandboxError("repo_url is required.")
        if not start_command:
            raise DaytonaSandboxError("start_command is required.")

        repository_path = "app"
        service_cwd = repository_path if not root_dir else f"{repository_path}/{root_dir}"
        setup_steps = []
        if install_command:
            setup_steps.append(
                {
                    "name": "install",
                    "command": install_command,
                    "cwd": service_cwd,
                    "env_vars": {},
                    "timeout_seconds": install_timeout_seconds,
                }
            )

        summary, previews = await asyncio.to_thread(
            self._launch_from_config_sync,
            organization_id=organization_id,
            repositories=[
                {
                    "name": "app",
                    "repo_url": repo_url,
                    "branch": branch,
                    "path": repository_path,
                    "shallow_clone": True,
                }
            ],
            file_overlays=[],
            env_files=[],
            setup_steps=setup_steps,
            services=[
                {
                    "name": "app",
                    "command": start_command,
                    "cwd": service_cwd,
                    "port": port,
                    "env_vars": {},
                    "readiness_timeout_seconds": startup_timeout_seconds,
                    "preview": True,
                    "primary": True,
                }
            ],
            snapshot_setup_steps=[],
            resources={},
            env_vars=env_vars or {},
            name=name,
            base_image=base_image,
            language="javascript",
            auto_stop_interval_minutes=auto_stop_interval_minutes,
            auto_archive_interval_minutes=auto_archive_interval_minutes,
            auto_delete_interval_minutes=auto_delete_interval_minutes,
            preview_expires_in_seconds=preview_expires_in_seconds,
            public=public,
            create_timeout_seconds=create_timeout_seconds,
        )
        if not previews:
            raise DaytonaSandboxError("No preview URL was created for the launched service.")
        return summary, previews[0]

    async def launch_from_config(
        self,
        *,
        organization_id: str,
        repositories: list[dict[str, Any]],
        env_files: list[dict[str, Any]],
        setup_steps: list[dict[str, Any]],
        services: list[dict[str, Any]],
        file_overlays: list[dict[str, Any]] | None = None,
        snapshot_setup_steps: list[dict[str, Any]] | None = None,
        resources: dict[str, Any] | None = None,
        env_vars: dict[str, str] | None = None,
        name: str | None = None,
        base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble",
        language: str = "javascript",
        auto_stop_interval_minutes: int = 60,
        auto_archive_interval_minutes: int = 24 * 60,
        auto_delete_interval_minutes: int = -1,
        preview_expires_in_seconds: int = 3600,
        public: bool = True,
        create_timeout_seconds: int = 300,
        snapshot_id: str | None = None,
        skip_setup_when_snapshot: bool = True,
        keep_failed_sandbox: bool = False,
    ) -> tuple[DaytonaSandboxSummary, list[DaytonaPreview]]:
        return await asyncio.to_thread(
            self._launch_from_config_sync,
            organization_id=organization_id,
            repositories=repositories,
            file_overlays=file_overlays or [],
            env_files=env_files,
            setup_steps=setup_steps,
            services=services,
            snapshot_setup_steps=snapshot_setup_steps or [],
            resources=resources or {},
            env_vars=env_vars or {},
            name=name,
            base_image=base_image,
            language=language,
            auto_stop_interval_minutes=auto_stop_interval_minutes,
            auto_archive_interval_minutes=auto_archive_interval_minutes,
            auto_delete_interval_minutes=auto_delete_interval_minutes,
            preview_expires_in_seconds=preview_expires_in_seconds,
            public=public,
            create_timeout_seconds=create_timeout_seconds,
            snapshot_id=snapshot_id,
            skip_setup_when_snapshot=skip_setup_when_snapshot,
            keep_failed_sandbox=keep_failed_sandbox,
        )

    async def prepare_snapshot_from_config(
        self,
        *,
        organization_id: str,
        repositories: list[dict[str, Any]],
        env_files: list[dict[str, Any]],
        setup_steps: list[dict[str, Any]],
        services: list[dict[str, Any]],
        file_overlays: list[dict[str, Any]] | None = None,
        resources: dict[str, Any] | None = None,
        env_vars: dict[str, str] | None = None,
        name: str | None = None,
        snapshot_name: str,
        base_snapshot_id: str | None = None,
        base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble",
        language: str = "javascript",
        auto_stop_interval_minutes: int = 60,
        auto_archive_interval_minutes: int = 24 * 60,
        auto_delete_interval_minutes: int = -1,
        public: bool = True,
        create_timeout_seconds: int = 900,
        snapshot_timeout_seconds: int = 1800,
        delete_sandbox_after_snapshot: bool = True,
    ) -> DaytonaPreparedSnapshot:
        return await asyncio.to_thread(
            self._prepare_snapshot_from_config_sync,
            organization_id=organization_id,
            repositories=repositories,
            file_overlays=file_overlays or [],
            env_files=env_files,
            setup_steps=setup_steps,
            services=services,
            resources=resources or {},
            env_vars=env_vars or {},
            name=name,
            snapshot_name=snapshot_name,
            base_snapshot_id=base_snapshot_id,
            base_image=base_image,
            language=language,
            auto_stop_interval_minutes=auto_stop_interval_minutes,
            auto_archive_interval_minutes=auto_archive_interval_minutes,
            auto_delete_interval_minutes=auto_delete_interval_minutes,
            public=public,
            create_timeout_seconds=create_timeout_seconds,
            snapshot_timeout_seconds=snapshot_timeout_seconds,
            delete_sandbox_after_snapshot=delete_sandbox_after_snapshot,
        )

    async def describe_sandbox(self, sandbox_id: str) -> DaytonaSandboxSummary:
        return await asyncio.to_thread(self._describe_sandbox_sync, sandbox_id)

    async def create_preview(
        self,
        sandbox_id: str,
        *,
        port: int,
        expires_in_seconds: int,
    ) -> DaytonaPreview:
        return await asyncio.to_thread(
            self._create_preview_sync,
            sandbox_id,
            port=port,
            expires_in_seconds=expires_in_seconds,
        )

    async def exec_command(
        self,
        sandbox_id: str,
        command: str,
        *,
        timeout: int = 30,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        error_prefix: str = "Sandbox command failed",
    ) -> str:
        return await asyncio.to_thread(
            self._exec_command_sync,
            sandbox_id,
            command,
            timeout=timeout,
            cwd=cwd,
            env=env,
            error_prefix=error_prefix,
        )

    async def tail_logs(self, sandbox_id: str, *, lines: int = 200) -> str:
        return await asyncio.to_thread(self._tail_logs_sync, sandbox_id, lines)

    async def stop_sandbox(self, sandbox_id: str) -> DaytonaSandboxSummary:
        return await asyncio.to_thread(self._stop_sandbox_sync, sandbox_id)

    async def delete_sandbox(self, sandbox_id: str) -> None:
        await asyncio.to_thread(self._delete_sandbox_sync, sandbox_id)

    def _sdk(self) -> SimpleNamespace:
        return self._sdk_loader()

    def _client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory()
        return self._sdk().Daytona()

    @staticmethod
    def _env_flag(name: str, *, default: bool = False) -> bool:
        raw_value = os.getenv(name)
        if raw_value is None:
            return default
        return raw_value.strip().lower() in {"1", "true", "yes", "on"}

    @staticmethod
    def _workspace_path(path: str | None) -> str:
        if not path:
            return WORKSPACE_DIR
        return f"{WORKSPACE_DIR}/{path.strip('/')}"

    @staticmethod
    def _build_labels(
        *,
        organization_id: str,
        repositories: list[dict[str, Any]],
        services: list[dict[str, Any]],
    ) -> dict[str, str]:
        hosts = sorted(
            {
                DaytonaSandboxService._repo_host(str(repo.get("repo_url", ""))).lower()
                for repo in repositories
                if repo.get("repo_url")
            }
        )
        preview_ports = [
            str(service.get("port"))
            for service in services
            if service.get("preview", True) and service.get("port")
        ]
        primary_service = next(
            (service for service in services if service.get("primary")),
            services[0] if services else {},
        )
        labels = {
            LABEL_KIND: "daytona_demo",
            LABEL_ORGANIZATION_ID: organization_id,
            LABEL_REPO_HOST: ",".join(hosts)[:255],
        }
        if primary_service.get("port"):
            labels[LABEL_PORT] = str(primary_service["port"])
        if preview_ports:
            labels[LABEL_PREVIEW_PORTS] = ",".join(preview_ports)
        if primary_service.get("cwd"):
            labels[LABEL_ROOT_DIR] = str(primary_service["cwd"])
        return labels

    @staticmethod
    def _build_image(image_cls: Any, *, base_image: str) -> Any:
        return (
            image_cls.base(base_image)
            .dockerfile_commands(
                [
                    "RUN apt-get update && apt-get install -y git curl bash ca-certificates openssh-client procps util-linux postgresql postgresql-contrib && rm -rf /var/lib/apt/lists/*",
                    "RUN curl -LsSf https://astral.sh/uv/install.sh | sh && ln -sf /root/.local/bin/uv /usr/local/bin/uv",
                    "RUN corepack enable || true",
                ]
            )
            .workdir(WORKSPACE_DIR)
        )

    @staticmethod
    def _build_resources(sdk: SimpleNamespace, resources: dict[str, Any] | None) -> Any | None:
        requested = {
            key: int(value)
            for key in ("cpu", "memory", "disk", "gpu")
            if (value := (resources or {}).get(key)) is not None
        }
        if not requested:
            return None
        resources_cls = getattr(sdk, "Resources", None)
        if resources_cls is None:
            raise DaytonaSandboxError("Installed Daytona SDK does not support sandbox resource configuration.")
        return resources_cls(**requested)

    @staticmethod
    def _run_command(
        sandbox: Any,
        command: str,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int | None = None,
        error_prefix: str,
    ) -> Any:
        try:
            response = sandbox.process.exec(command, cwd=cwd, env=env, timeout=timeout)
        except Exception as exc:
            raise DaytonaSandboxError(f"{error_prefix}: {exc}") from exc
        if getattr(response, "exit_code", 1) != 0:
            output = (getattr(response, "result", "") or "").strip()
            detail = output or "No stdout returned."
            raise DaytonaSandboxError(f"{error_prefix} (exit_code={response.exit_code}): {detail}")
        return response

    @staticmethod
    def _create_name(name: str | None) -> str:
        if name:
            return name
        return f"hobbes-demo-{uuid4().hex[:10]}"

    @staticmethod
    def _log_path_for_service(service_name: str) -> str:
        sanitized = "".join(
            char if char.isalnum() or char in {"-", "_"} else "_"
            for char in service_name
        )
        return f"/tmp/hobbes-demo-{sanitized}.log"

    @staticmethod
    def _pid_path_for_service(service_name: str) -> str:
        sanitized = "".join(
            char if char.isalnum() or char in {"-", "_"} else "_"
            for char in service_name
        )
        return f"/tmp/hobbes-demo-{sanitized}.pid"

    @staticmethod
    def _repo_host(repo_url: str) -> str:
        if "://" in repo_url:
            return urlsplit(repo_url).hostname or ""
        if "@" in repo_url and ":" in repo_url:
            return repo_url.split("@", 1)[1].split(":", 1)[0]
        return repo_url.split("/", 1)[0]

    @staticmethod
    def _safe_repo_url(repo_url: str) -> str:
        if "://" not in repo_url:
            return repo_url
        parsed = urlsplit(repo_url)
        host = parsed.hostname or ""
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urlunsplit((parsed.scheme, host, parsed.path, parsed.query, parsed.fragment))

    @staticmethod
    def _safe_repo_metadata(repository: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": repository.get("name"),
            "repo_url": DaytonaSandboxService._safe_repo_url(str(repository.get("repo_url", ""))),
            "branch": repository.get("branch"),
            "path": repository.get("path") or repository.get("name"),
            "auth_type": (repository.get("auth") or {}).get("type"),
        }

    @staticmethod
    def _build_env_file_content(env_file: dict[str, Any]) -> str:
        lines: list[str] = []
        content = env_file.get("content")
        if content:
            lines.append(str(content).rstrip("\n"))
        for key, value in (env_file.get("variables") or {}).items():
            if not key:
                continue
            safe_key = "".join(char for char in str(key) if char.isalnum() or char == "_")
            if safe_key != key or not safe_key:
                raise DaytonaSandboxError(f"Invalid environment variable name for env file: {key}")
            escaped = str(value).replace("\n", "\\n")
            lines.append(f"{safe_key}={escaped}")
        return "\n".join(lines).rstrip("\n") + "\n"

    def _write_env_file(self, sandbox: Any, env_file: dict[str, Any]) -> None:
        self._write_text_file(
            sandbox,
            path=str(env_file["path"]),
            content=self._build_env_file_content(env_file),
            timeout=30,
            error_prefix=f"Failed to write env file {env_file['path']}",
        )

    def _write_text_file(
        self,
        sandbox: Any,
        *,
        path: str,
        content: str,
        timeout: int = 60,
        error_prefix: str,
    ) -> None:
        workspace_path = self._workspace_path(path)
        parent_dir = workspace_path.rsplit("/", 1)[0]
        encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
        setup_script = f"mkdir -p {shlex.quote(parent_dir)} && : > {shlex.quote(workspace_path)}"
        self._run_command(
            sandbox,
            f"bash -lc {shlex.quote(setup_script)}",
            timeout=timeout,
            error_prefix=error_prefix,
        )
        chunk_size = 24 * 1024
        for offset in range(0, len(encoded), chunk_size):
            chunk = encoded[offset:offset + chunk_size]
            script = f"printf %s {shlex.quote(chunk)} | base64 -d >> {shlex.quote(workspace_path)}"
            self._run_command(
                sandbox,
                f"bash -lc {shlex.quote(script)}",
                timeout=timeout,
                error_prefix=error_prefix,
            )

    def _write_base64_file(
        self,
        sandbox: Any,
        *,
        path: str,
        content_base64: str,
        timeout: int = 60,
        error_prefix: str,
    ) -> None:
        workspace_path = self._workspace_path(path)
        parent_dir = workspace_path.rsplit("/", 1)[0]
        setup_script = f"mkdir -p {shlex.quote(parent_dir)} && : > {shlex.quote(workspace_path)}"
        self._run_command(
            sandbox,
            f"bash -lc {shlex.quote(setup_script)}",
            timeout=timeout,
            error_prefix=error_prefix,
        )
        chunk_size = 24 * 1024
        for offset in range(0, len(content_base64), chunk_size):
            chunk = content_base64[offset:offset + chunk_size]
            script = f"printf %s {shlex.quote(chunk)} | base64 -d >> {shlex.quote(workspace_path)}"
            self._run_command(
                sandbox,
                f"bash -lc {shlex.quote(script)}",
                timeout=timeout,
                error_prefix=error_prefix,
            )

    def _write_file_overlay(self, sandbox: Any, overlay: dict[str, Any]) -> None:
        path = str(overlay["path"])
        if overlay.get("content_base64") is not None:
            self._write_base64_file(
                sandbox,
                path=path,
                content_base64=str(overlay.get("content_base64") or ""),
                timeout=int(overlay.get("timeout_seconds") or 60),
                error_prefix=f"Failed to write file overlay {path}",
            )
            return
        self._write_text_file(
            sandbox,
            path=path,
            content=str(overlay.get("content") or ""),
            timeout=int(overlay.get("timeout_seconds") or 60),
            error_prefix=f"Failed to write file overlay {path}",
        )

    def _write_git_ssh_auth(self, sandbox: Any, repository: dict[str, Any]) -> dict[str, str]:
        auth = repository.get("auth") or {}
        private_key = auth.get("private_key")
        if not private_key:
            raise DaytonaSandboxError(f"Missing SSH private key for repository {repository['name']}")

        repo_name = str(repository["name"])
        host = self._repo_host(str(repository["repo_url"]))
        if not host:
            raise DaytonaSandboxError(f"Could not infer Git host for repository {repository['name']}")

        key_path = f"/tmp/hobbes-git-{repo_name}"
        known_hosts_path = f"/tmp/hobbes-known-hosts-{repo_name}"
        encoded_key = base64.b64encode((private_key.rstrip("\n") + "\n").encode("utf-8")).decode("ascii")
        script = (
            f"printf %s {shlex.quote(encoded_key)} | base64 -d > {shlex.quote(key_path)} && "
            f"chmod 600 {shlex.quote(key_path)} && "
        )
        known_hosts = auth.get("known_hosts")
        if known_hosts:
            encoded_known_hosts = base64.b64encode(
                (str(known_hosts).rstrip("\n") + "\n").encode("utf-8")
            ).decode("ascii")
            script += (
                f"printf %s {shlex.quote(encoded_known_hosts)} | base64 -d > "
                f"{shlex.quote(known_hosts_path)}"
            )
        else:
            script += f"ssh-keyscan -H {shlex.quote(host)} > {shlex.quote(known_hosts_path)}"

        self._run_command(
            sandbox,
            f"bash -lc {shlex.quote(script)}",
            timeout=30,
            error_prefix=f"Failed to configure SSH auth for repository {repository['name']}",
        )
        return {
            "GIT_SSH_COMMAND": (
                f"ssh -i {key_path} "
                f"-o UserKnownHostsFile={known_hosts_path} "
                "-o IdentitiesOnly=yes "
                "-o StrictHostKeyChecking=yes"
            )
        }

    def _write_git_token_auth(self, sandbox: Any, repository: dict[str, Any]) -> dict[str, str]:
        auth = repository.get("auth") or {}
        token = auth.get("token")
        if not token:
            raise DaytonaSandboxError(f"Missing GitHub token for repository {repository['name']}")

        repo_name = str(repository["name"])
        askpass_path = f"/tmp/hobbes-git-askpass-{repo_name}.sh"
        script_content = """#!/bin/sh
case "$1" in
  *Username*) printf '%s\\n' "$GIT_USERNAME" ;;
  *Password*) printf '%s\\n' "$GIT_PASSWORD" ;;
  *) printf '\\n' ;;
esac
"""
        encoded = base64.b64encode(script_content.encode("utf-8")).decode("ascii")
        setup_script = (
            f"printf %s {shlex.quote(encoded)} | base64 -d > {shlex.quote(askpass_path)} && "
            f"chmod 700 {shlex.quote(askpass_path)}"
        )
        self._run_command(
            sandbox,
            f"bash -lc {shlex.quote(setup_script)}",
            timeout=30,
            error_prefix=f"Failed to configure token auth for repository {repository['name']}",
        )
        return {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": askpass_path,
            "GIT_USERNAME": str(auth.get("username") or "x-access-token"),
            "GIT_PASSWORD": str(token),
        }

    def _clone_repository(self, sandbox: Any, repository: dict[str, Any]) -> None:
        repo_url = str(repository["repo_url"])
        destination = self._workspace_path(repository.get("path") or repository["name"])
        logger.info(
            "Cloning Daytona repository %s into %s",
            self._safe_repo_url(repo_url),
            destination,
        )
        env: dict[str, str] | None = None
        auth = repository.get("auth") or {}
        if auth.get("type") == "ssh_key":
            env = self._write_git_ssh_auth(sandbox, repository)
        elif auth.get("type") == "github_token":
            env = self._write_git_token_auth(sandbox, repository)

        clone_command = ["git", "clone"]
        if repository.get("shallow_clone", True):
            clone_command.extend(["--depth", "1"])
        if repository.get("branch"):
            clone_command.extend(["--branch", str(repository["branch"])])
        clone_command.extend([repo_url, destination])
        self._run_command(
            sandbox,
            " ".join(shlex.quote(part) for part in clone_command),
            cwd=WORKSPACE_DIR,
            env=env,
            timeout=10 * 60,
            error_prefix=f"Failed to clone {self._safe_repo_url(repo_url)}",
        )

    def _run_setup_step(
        self,
        sandbox: Any,
        step: dict[str, Any],
        *,
        env_vars: dict[str, str],
    ) -> dict[str, Any] | None:
        cwd = self._workspace_path(step.get("cwd"))
        merged_env = {**env_vars, **(step.get("env_vars") or {})}
        logger.info(
            "Running Daytona setup step %s in %s",
            step.get("name") or step["command"],
            cwd,
        )
        try:
            self._run_command(
                sandbox,
                str(step["command"]),
                cwd=cwd,
                env=merged_env or None,
                timeout=int(step.get("timeout_seconds") or 1800),
                error_prefix=f"Setup step failed: {step.get('name') or step['command']}",
            )
            return None
        except DaytonaSandboxError as exc:
            if not step.get("agent_remediation"):
                raise
            logger.info(
                "Invoking repo demo setup agent after step %s failed: %s",
                step.get("name") or step["command"],
                exc,
            )
            agent = RepoDemoSetupAgent(
                command_runner=lambda command, action_cwd, action_env, timeout: sandbox.process.exec(
                    command,
                    cwd=action_cwd,
                    env=action_env,
                    timeout=timeout,
                )
            )
            result = agent.remediate_setup_failure(
                failed_step=step,
                error=exc,
                cwd=cwd,
                env_vars=merged_env,
            )
            if result.resolved:
                logger.info(
                    "Repo demo setup agent resolved step %s: %s",
                    step.get("name") or step["command"],
                    result.reason,
                )
                return result.to_metadata()
            failure_metadata = result.to_metadata()
            logger.warning(
                "Repo demo setup agent could not resolve step %s: %s; actions=%s",
                step.get("name") or step["command"],
                result.reason,
                failure_metadata.get("actions"),
            )
            raise DaytonaSandboxError(
                f"{exc}\nSetup agent could not resolve failure: {json.dumps(failure_metadata)}"
            ) from exc

    def _start_service(
        self,
        sandbox: Any,
        service: dict[str, Any],
        *,
        env_vars: dict[str, str],
    ) -> str:
        service_name = str(service["name"])
        cwd = self._workspace_path(service.get("cwd"))
        port = int(service["port"])
        log_path = self._log_path_for_service(service_name)
        pid_path = self._pid_path_for_service(service_name)
        merged_env = {"PORT": str(port), **env_vars, **(service.get("env_vars") or {})}
        service_script = f"set -e\n{service['command']}"
        launch_script = (
            f"cd {shlex.quote(cwd)} && "
            f"setsid -f bash -lc {shlex.quote(service_script)} "
            f"> {shlex.quote(log_path)} 2>&1 < /dev/null & "
            f"echo $! > {shlex.quote(pid_path)} && "
            f"sleep 0.1 && test -s {shlex.quote(pid_path)}"
        )
        logger.info(
            "Starting Daytona service %s on port %s in %s; logs=%s",
            service_name,
            port,
            cwd,
            log_path,
        )
        self._run_command(
            sandbox,
            f"bash -lc {shlex.quote(launch_script)}",
            timeout=10,
            env=merged_env,
            error_prefix=f"Failed to start service {service_name}",
        )
        return log_path

    def _wait_for_service(self, sandbox: Any, service: dict[str, Any], log_path: str) -> None:
        port = int(service["port"])
        timeout = int(service.get("readiness_timeout_seconds") or 180)
        readiness_path = self._readiness_path_for_service(service)
        wait_iterations = max(1, timeout // 2)
        logger.info(
            "Waiting for Daytona service %s on port %s%s for up to %ss",
            service["name"],
            port,
            readiness_path,
            timeout,
        )
        wait_script = (
            f"for i in $(seq 1 {wait_iterations}); do "
            f"curl -fsS --max-time 2 http://127.0.0.1:{port}{shlex.quote(readiness_path)} >/dev/null 2>&1 && exit 0; "
            "sleep 2; "
            "done; "
            "echo '--- process list ---'; "
            "ps -ef || true; "
            "echo '--- service pid ---'; "
            f"test -f {shlex.quote(self._pid_path_for_service(str(service['name'])))} && "
            f"cat {shlex.quote(self._pid_path_for_service(str(service['name'])))} || true; "
            "echo '--- service log ---'; "
            f"test -f {shlex.quote(log_path)} && tail -n 200 {shlex.quote(log_path)}; "
            "exit 1"
        )
        self._run_command(
            sandbox,
            f"bash -lc {shlex.quote(wait_script)}",
            timeout=timeout + 10,
            error_prefix=f"Service {service['name']} never started listening on port {port}",
        )

    def _wait_for_services(
        self,
        sandbox: Any,
        services: list[dict[str, Any]],
        service_logs: dict[str, str],
    ) -> list[dict[str, Any]]:
        if not services:
            return []

        def wait_for(service: dict[str, Any]) -> dict[str, Any]:
            readiness_started_at = time.monotonic()
            self._wait_for_service(sandbox, service, service_logs[str(service["name"])])
            return {
                "name": service.get("name"),
                "seconds": round(time.monotonic() - readiness_started_at, 3),
                "status": "ready",
            }

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(services)) as executor:
            futures = [executor.submit(wait_for, service) for service in services]
            return [future.result() for future in concurrent.futures.as_completed(futures)]

    @staticmethod
    def _readiness_path_for_service(service: dict[str, Any]) -> str:
        raw_path = str(service.get("readiness_path") or "/").strip() or "/"
        if not raw_path.startswith("/"):
            raw_path = f"/{raw_path}"
        if any(part in {".", ".."} for part in raw_path.split("/")):
            raise DaytonaSandboxError(f"Invalid readiness path for service {service.get('name')}: {raw_path}")
        return raw_path

    def _launch_from_config_sync(
        self,
        *,
        organization_id: str,
        repositories: list[dict[str, Any]],
        file_overlays: list[dict[str, Any]],
        env_files: list[dict[str, Any]],
        setup_steps: list[dict[str, Any]],
        services: list[dict[str, Any]],
        snapshot_setup_steps: list[dict[str, Any]],
        resources: dict[str, Any],
        env_vars: dict[str, str],
        name: str | None,
        base_image: str,
        language: str,
        auto_stop_interval_minutes: int,
        auto_archive_interval_minutes: int,
        auto_delete_interval_minutes: int,
        preview_expires_in_seconds: int,
        public: bool,
        create_timeout_seconds: int,
        snapshot_id: str | None = None,
        skip_setup_when_snapshot: bool = True,
        keep_failed_sandbox: bool = False,
    ) -> tuple[DaytonaSandboxSummary, list[DaytonaPreview]]:
        sdk = self._sdk()
        client = self._client()
        sandbox_name = self._create_name(name)
        image = None if snapshot_id else self._build_image(sdk.Image, base_image=base_image)
        sandbox_resources = None if snapshot_id else self._build_resources(sdk, resources)
        launch_started_at = time.monotonic()
        timing: dict[str, Any] = {
            "launch_mode": "snapshot" if snapshot_id else "cold",
        }
        if snapshot_id:
            timing["snapshot_id"] = snapshot_id

        common_params = {
            "name": sandbox_name,
            "language": language,
            "env_vars": env_vars or None,
            "labels": self._build_labels(
                organization_id=organization_id,
                repositories=repositories,
                services=services,
            ),
            "public": public,
            "auto_stop_interval": auto_stop_interval_minutes,
            "auto_archive_interval": auto_archive_interval_minutes,
            "auto_delete_interval": auto_delete_interval_minutes,
        }
        if snapshot_id:
            params = sdk.CreateSandboxFromSnapshotParams(
                **common_params,
                snapshot=snapshot_id,
            )
        else:
            params = sdk.CreateSandboxFromImageParams(
                **common_params,
                image=image,
                resources=sandbox_resources,
            )

        previews: list[DaytonaPreview] = []
        try:
            logger.info(
                "Creating Daytona sandbox %s for organization %s with %d repos and %d services",
                sandbox_name,
                organization_id,
                len(repositories),
                len(services),
            )
            phase_started_at = time.monotonic()
            sandbox = client.create(
                params,
                timeout=create_timeout_seconds,
                on_snapshot_create_logs=lambda chunk: logger.info(
                    "[daytona snapshot %s] %s",
                    sandbox_name,
                    chunk.rstrip(),
                ),
            )
            timing["sandbox_create_seconds"] = round(time.monotonic() - phase_started_at, 3)
            logger.info(
                "Created Daytona sandbox %s (%s)",
                sandbox_name,
                getattr(sandbox, "id", "<unknown>"),
            )

            repository_timings: list[dict[str, Any]] = []
            if snapshot_id and skip_setup_when_snapshot:
                timing["clone_seconds"] = 0
                timing["repositories"] = [
                    {
                        "name": repository.get("name"),
                        "seconds": 0,
                        "status": "skipped",
                    }
                    for repository in repositories
                ]
            else:
                phase_started_at = time.monotonic()
                for repository in repositories:
                    repo_started_at = time.monotonic()
                    self._clone_repository(sandbox, repository)
                    repository_timings.append(
                        {
                            "name": repository.get("name"),
                            "seconds": round(time.monotonic() - repo_started_at, 3),
                        }
                    )
                timing["clone_seconds"] = round(time.monotonic() - phase_started_at, 3)
                timing["repositories"] = repository_timings

            phase_started_at = time.monotonic()
            for env_file in env_files:
                logger.info("Writing Daytona env file %s", env_file.get("path"))
                self._write_env_file(sandbox, env_file)
            timing["env_file_write_seconds"] = round(time.monotonic() - phase_started_at, 3)

            if snapshot_id and skip_setup_when_snapshot:
                timing["file_overlay_seconds"] = 0
                timing["file_overlays"] = [
                    {
                        "path": overlay.get("path"),
                        "bytes": len(str(overlay.get("content") or ""))
                        or int(len(str(overlay.get("content_base64") or "")) * 0.75),
                        "status": "skipped",
                    }
                    for overlay in file_overlays
                ]
            else:
                phase_started_at = time.monotonic()
                for overlay in file_overlays:
                    logger.info("Writing Daytona file overlay %s", overlay.get("path"))
                    self._write_file_overlay(sandbox, overlay)
                timing["file_overlay_seconds"] = round(time.monotonic() - phase_started_at, 3)
                timing["file_overlays"] = [
                    {
                        "path": overlay.get("path"),
                        "bytes": len(str(overlay.get("content") or ""))
                        or int(len(str(overlay.get("content_base64") or "")) * 0.75),
                    }
                    for overlay in file_overlays
                ]

            setup_agent_results: list[dict[str, Any]] = []
            setup_step_timings: list[dict[str, Any]] = []
            if snapshot_id and skip_setup_when_snapshot:
                timing["setup_seconds"] = 0
                timing["setup_steps"] = [
                    {
                        "name": step.get("name") or step.get("command"),
                        "seconds": 0,
                        "status": "skipped",
                    }
                    for step in setup_steps
                ]
                snapshot_setup_step_timings: list[dict[str, Any]] = []
                phase_started_at = time.monotonic()
                for step in snapshot_setup_steps:
                    step_started_at = time.monotonic()
                    self._run_setup_step(sandbox, step, env_vars=env_vars)
                    snapshot_setup_step_timings.append(
                        {
                            "name": step.get("name") or step.get("command"),
                            "seconds": round(time.monotonic() - step_started_at, 3),
                            "status": "completed",
                        }
                    )
                timing["snapshot_setup_seconds"] = round(time.monotonic() - phase_started_at, 3)
                timing["snapshot_setup_steps"] = snapshot_setup_step_timings
            else:
                phase_started_at = time.monotonic()
                for step in setup_steps:
                    step_started_at = time.monotonic()
                    agent_result = self._run_setup_step(sandbox, step, env_vars=env_vars)
                    setup_step_timings.append(
                        {
                            "name": step.get("name") or step.get("command"),
                            "seconds": round(time.monotonic() - step_started_at, 3),
                        }
                    )
                    if agent_result:
                        setup_agent_results.append(
                            {
                                "step": step.get("name") or step.get("command"),
                                **agent_result,
                            }
                        )
                timing["setup_seconds"] = round(time.monotonic() - phase_started_at, 3)
                timing["setup_steps"] = setup_step_timings

            service_logs: dict[str, str] = {}
            service_start_timings: list[dict[str, Any]] = []
            phase_started_at = time.monotonic()
            for service in services:
                service_started_at = time.monotonic()
                log_path = self._start_service(sandbox, service, env_vars=env_vars)
                service_logs[str(service["name"])] = log_path
                service_start_timings.append(
                    {
                        "name": service.get("name"),
                        "seconds": round(time.monotonic() - service_started_at, 3),
                    }
                )
            timing["service_start_seconds"] = round(time.monotonic() - phase_started_at, 3)
            timing["service_starts"] = service_start_timings

            phase_started_at = time.monotonic()
            service_readiness_timings = self._wait_for_services(sandbox, services, service_logs)
            timing["service_readiness_seconds"] = round(time.monotonic() - phase_started_at, 3)
            timing["service_readiness_mode"] = "parallel"
            timing["service_readiness"] = service_readiness_timings

            phase_started_at = time.monotonic()
            for service in services:
                if not service.get("preview", True):
                    continue
                port = int(service["port"])
                preview = sandbox.create_signed_preview_url(
                    port,
                    expires_in_seconds=preview_expires_in_seconds,
                )
                logger.info(
                    "Created Daytona preview for service %s on port %s",
                    service["name"],
                    port,
                )
                previews.append(
                    DaytonaPreview(
                        url=preview.url,
                        expires_in_seconds=preview_expires_in_seconds,
                        service_name=str(service["name"]),
                        port=port,
                    )
                )
            timing["preview_create_seconds"] = round(time.monotonic() - phase_started_at, 3)
            timing["total_seconds"] = round(time.monotonic() - launch_started_at, 3)

            primary_service = next(
                (service for service in services if service.get("primary")),
                services[0],
            )
            summary = self._summary_from_sandbox(
                sandbox,
                organization_id=organization_id,
                metadata={
                    "port": primary_service.get("port"),
                    "repositories": [
                        self._safe_repo_metadata(repo)
                        for repo in repositories
                    ],
                    "services": [
                        {
                            "name": service.get("name"),
                            "port": service.get("port"),
                            "cwd": service.get("cwd"),
                            "readiness_path": service.get("readiness_path") or "/",
                            "preview": service.get("preview", True),
                            "primary": bool(service.get("primary")),
                            "log_path": service_logs.get(str(service.get("name"))),
                        }
                        for service in services
                    ],
                    "base_image": base_image,
                    "snapshot_id": snapshot_id,
                    "launch_mode": timing["launch_mode"],
                    "setup_skipped": bool(snapshot_id and skip_setup_when_snapshot),
                    "env_file_paths": [env_file.get("path") for env_file in env_files],
                    "server_log_path": service_logs.get(str(primary_service.get("name"))),
                    "setup_agent": {
                        "enabled": bool(setup_agent_results),
                        "results": setup_agent_results,
                    },
                    "timing": timing,
                },
            )
            return summary, previews
        except Exception as exc:
            if "sandbox" in locals():
                logger.exception(
                    "Daytona sandbox launch failed for %s (%s)",
                    sandbox_name,
                    getattr(sandbox, "id", "<unknown>"),
                )
                if keep_failed_sandbox or self._env_flag("DAYTONA_DEMO_KEEP_FAILED_SANDBOX"):
                    logger.warning(
                        "Keeping failed Daytona sandbox %s for post-failure inspection",
                        getattr(sandbox, "id", "<unknown>"),
                    )
                    summary = self._summary_from_sandbox(
                        sandbox,
                        organization_id=organization_id,
                        metadata={
                            "repositories": [
                                self._safe_repo_metadata(repo)
                                for repo in repositories
                            ],
                            "services": [
                                {
                                    "name": service.get("name"),
                                    "port": service.get("port"),
                                    "cwd": service.get("cwd"),
                                    "readiness_path": service.get("readiness_path") or "/",
                                    "preview": service.get("preview", True),
                                    "primary": bool(service.get("primary")),
                                }
                                for service in services
                            ],
                            "base_image": base_image,
                            "snapshot_id": snapshot_id,
                            "launch_mode": timing["launch_mode"],
                            "setup_skipped": bool(snapshot_id and skip_setup_when_snapshot),
                            "env_file_paths": [env_file.get("path") for env_file in env_files],
                            "timing": timing,
                            "launch_failed": True,
                            "failure_error": str(exc),
                        },
                    )
                    raise DaytonaSandboxLaunchError(
                        str(exc),
                        sandbox=summary,
                        previews=previews,
                    ) from exc
                try:
                    sandbox.delete(timeout=120)
                except Exception:
                    logger.warning(
                        "Failed to delete Daytona sandbox %s after launch error",
                        getattr(sandbox, "id", "<unknown>"),
                        exc_info=True,
                    )
            raise

    def _prepare_snapshot_from_config_sync(
        self,
        *,
        organization_id: str,
        repositories: list[dict[str, Any]],
        file_overlays: list[dict[str, Any]],
        env_files: list[dict[str, Any]],
        setup_steps: list[dict[str, Any]],
        services: list[dict[str, Any]],
        resources: dict[str, Any],
        env_vars: dict[str, str],
        name: str | None,
        snapshot_name: str,
        base_snapshot_id: str | None,
        base_image: str,
        language: str,
        auto_stop_interval_minutes: int,
        auto_archive_interval_minutes: int,
        auto_delete_interval_minutes: int,
        public: bool,
        create_timeout_seconds: int,
        snapshot_timeout_seconds: int,
        delete_sandbox_after_snapshot: bool,
    ) -> DaytonaPreparedSnapshot:
        sdk = self._sdk()
        client = self._client()
        sandbox_name = self._create_name(name)
        image = None if base_snapshot_id else self._build_image(sdk.Image, base_image=base_image)
        sandbox_resources = None if base_snapshot_id else self._build_resources(sdk, resources)
        prepare_started_at = time.monotonic()
        timing: dict[str, Any] = {"launch_mode": "prepare", "snapshot_name": snapshot_name}
        if base_snapshot_id:
            timing["base_snapshot_id"] = base_snapshot_id

        common_params = {
            "name": sandbox_name,
            "language": language,
            "env_vars": env_vars or None,
            "labels": self._build_labels(
                organization_id=organization_id,
                repositories=repositories,
                services=services,
            ),
            "public": public,
            "auto_stop_interval": auto_stop_interval_minutes,
            "auto_archive_interval": auto_archive_interval_minutes,
            "auto_delete_interval": auto_delete_interval_minutes,
        }
        if base_snapshot_id:
            params = sdk.CreateSandboxFromSnapshotParams(
                **common_params,
                snapshot=base_snapshot_id,
            )
        else:
            params = sdk.CreateSandboxFromImageParams(
                **common_params,
                image=image,
                resources=sandbox_resources,
            )

        try:
            logger.info(
                "Preparing Daytona snapshot %s in sandbox %s for organization %s",
                snapshot_name,
                sandbox_name,
                organization_id,
            )
            phase_started_at = time.monotonic()
            sandbox = client.create(
                params,
                timeout=create_timeout_seconds,
                on_snapshot_create_logs=lambda chunk: logger.info(
                    "[daytona prepare image %s] %s",
                    sandbox_name,
                    chunk.rstrip(),
                ),
            )
            timing["sandbox_create_seconds"] = round(time.monotonic() - phase_started_at, 3)

            repository_timings: list[dict[str, Any]] = []
            phase_started_at = time.monotonic()
            for repository in repositories:
                repo_started_at = time.monotonic()
                self._clone_repository(sandbox, repository)
                repository_timings.append(
                    {
                        "name": repository.get("name"),
                        "seconds": round(time.monotonic() - repo_started_at, 3),
                    }
                )
            timing["clone_seconds"] = round(time.monotonic() - phase_started_at, 3)
            timing["repositories"] = repository_timings

            phase_started_at = time.monotonic()
            for env_file in env_files:
                logger.info("Writing Daytona prepare env file %s", env_file.get("path"))
                self._write_env_file(sandbox, env_file)
            timing["env_file_write_seconds"] = round(time.monotonic() - phase_started_at, 3)

            phase_started_at = time.monotonic()
            for overlay in file_overlays:
                logger.info("Writing Daytona prepare file overlay %s", overlay.get("path"))
                self._write_file_overlay(sandbox, overlay)
            timing["file_overlay_seconds"] = round(time.monotonic() - phase_started_at, 3)
            timing["file_overlays"] = [
                {
                    "path": overlay.get("path"),
                    "bytes": len(str(overlay.get("content") or ""))
                    or int(len(str(overlay.get("content_base64") or "")) * 0.75),
                }
                for overlay in file_overlays
            ]

            setup_agent_results: list[dict[str, Any]] = []
            setup_step_timings: list[dict[str, Any]] = []
            phase_started_at = time.monotonic()
            for step in setup_steps:
                step_started_at = time.monotonic()
                agent_result = self._run_setup_step(sandbox, step, env_vars=env_vars)
                setup_step_timings.append(
                    {
                        "name": step.get("name") or step.get("command"),
                        "seconds": round(time.monotonic() - step_started_at, 3),
                    }
                )
                if agent_result:
                    setup_agent_results.append(
                        {
                            "step": step.get("name") or step.get("command"),
                            **agent_result,
                        }
                    )
            timing["setup_seconds"] = round(time.monotonic() - phase_started_at, 3)
            timing["setup_steps"] = setup_step_timings

            if not hasattr(sandbox, "_experimental_create_snapshot"):
                raise DaytonaSandboxError(
                    "Installed Daytona SDK does not support snapshot creation from a prepared sandbox."
                )

            phase_started_at = time.monotonic()
            sandbox._experimental_create_snapshot(snapshot_name, timeout=snapshot_timeout_seconds)
            timing["snapshot_create_seconds"] = round(time.monotonic() - phase_started_at, 3)
            timing["total_prepare_seconds"] = round(time.monotonic() - prepare_started_at, 3)

            primary_service = next(
                (service for service in services if service.get("primary")),
                services[0] if services else {},
            )
            summary = self._summary_from_sandbox(
                sandbox,
                organization_id=organization_id,
                metadata={
                    "port": primary_service.get("port"),
                    "repositories": [
                        self._safe_repo_metadata(repo)
                        for repo in repositories
                    ],
                    "services": [
                        {
                            "name": service.get("name"),
                            "port": service.get("port"),
                            "cwd": service.get("cwd"),
                            "readiness_path": service.get("readiness_path") or "/",
                            "preview": service.get("preview", True),
                            "primary": bool(service.get("primary")),
                        }
                        for service in services
                    ],
                    "base_image": base_image,
                    "base_snapshot_id": base_snapshot_id,
                    "snapshot_name": snapshot_name,
                    "launch_mode": "prepare",
                    "env_file_paths": [env_file.get("path") for env_file in env_files],
                    "setup_agent": {
                        "enabled": bool(setup_agent_results),
                        "results": setup_agent_results,
                    },
                    "timing": timing,
                },
            )

            prepared = DaytonaPreparedSnapshot(
                snapshot_name=snapshot_name,
                sandbox=summary,
                metadata=summary.metadata,
            )
            if delete_sandbox_after_snapshot:
                try:
                    sandbox.delete(timeout=120)
                except Exception:
                    logger.warning(
                        "Failed to delete Daytona prepare sandbox %s after snapshot %s",
                        getattr(sandbox, "id", "<unknown>"),
                        snapshot_name,
                        exc_info=True,
                    )
            return prepared
        except Exception:
            if "sandbox" in locals():
                logger.exception(
                    "Daytona snapshot prepare failed for %s (%s)",
                    sandbox_name,
                    getattr(sandbox, "id", "<unknown>"),
                )
                if self._env_flag("DAYTONA_DEMO_KEEP_FAILED_SANDBOX"):
                    logger.warning(
                        "Keeping failed Daytona prepare sandbox %s because DAYTONA_DEMO_KEEP_FAILED_SANDBOX is enabled",
                        getattr(sandbox, "id", "<unknown>"),
                    )
                    raise
                try:
                    sandbox.delete(timeout=120)
                except Exception:
                    logger.warning(
                        "Failed to delete Daytona prepare sandbox %s after prepare error",
                        getattr(sandbox, "id", "<unknown>"),
                        exc_info=True,
                    )
            raise

    def _describe_sandbox_sync(self, sandbox_id: str) -> DaytonaSandboxSummary:
        sandbox = self._client().get(sandbox_id)
        labels = dict(getattr(sandbox, "labels", {}) or {})
        organization_id = labels.get(LABEL_ORGANIZATION_ID, "")
        metadata = {
            "port": labels.get(LABEL_PORT),
            "root_dir": labels.get(LABEL_ROOT_DIR),
            "server_log_path": SERVER_LOG_PATH,
        }
        return self._summary_from_sandbox(
            sandbox,
            organization_id=organization_id,
            metadata=metadata,
        )

    def _create_preview_sync(
        self,
        sandbox_id: str,
        *,
        port: int,
        expires_in_seconds: int,
    ) -> DaytonaPreview:
        sandbox = self._client().get(sandbox_id)
        state = str(getattr(sandbox, "state", "") or "").lower()
        if state and state != "started":
            sandbox.start(timeout=120)
        preview = sandbox.create_signed_preview_url(
            port,
            expires_in_seconds=expires_in_seconds,
        )
        return DaytonaPreview(
            url=preview.url,
            expires_in_seconds=expires_in_seconds,
            port=port,
        )

    def _tail_logs_sync(self, sandbox_id: str, lines: int) -> str:
        sandbox = self._client().get(sandbox_id)
        script = (
            "for log in /tmp/hobbes-demo*.log; do "
            "test -f \"$log\" || continue; "
            "printf '\\n== %s ==\\n' \"$log\"; "
            f"tail -n {max(1, lines)} \"$log\"; "
            "done"
        )
        response = sandbox.process.exec(f"bash -lc {shlex.quote(script)}", timeout=30)
        return getattr(response, "result", "") or ""

    def _exec_command_sync(
        self,
        sandbox_id: str,
        command: str,
        *,
        timeout: int,
        cwd: str | None,
        env: dict[str, str] | None,
        error_prefix: str,
    ) -> str:
        sandbox = self._client().get(sandbox_id)
        response = self._run_command(
            sandbox,
            command,
            cwd=cwd,
            env=env,
            timeout=timeout,
            error_prefix=error_prefix,
        )
        return getattr(response, "result", "") or ""

    def _stop_sandbox_sync(self, sandbox_id: str) -> DaytonaSandboxSummary:
        sandbox = self._client().get(sandbox_id)
        sandbox.stop(timeout=120)
        return self._describe_sandbox_sync(sandbox_id)

    def _delete_sandbox_sync(self, sandbox_id: str) -> None:
        sandbox = self._client().get(sandbox_id)
        sandbox.delete(timeout=120)

    @staticmethod
    def _summary_from_sandbox(
        sandbox: Any,
        *,
        organization_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> DaytonaSandboxSummary:
        return DaytonaSandboxSummary(
            sandbox_id=str(getattr(sandbox, "id", "")),
            name=getattr(sandbox, "name", None),
            state=getattr(sandbox, "state", None),
            organization_id=organization_id,
            labels=dict(getattr(sandbox, "labels", {}) or {}),
            metadata=metadata or {},
        )


daytona_demo_service = DaytonaSandboxService()
