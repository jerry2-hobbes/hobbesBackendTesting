from __future__ import annotations

from types import SimpleNamespace

import pytest

from daytona_demo.service import (
    LABEL_ORGANIZATION_ID,
    LABEL_PREVIEW_PORTS,
    LABEL_PORT,
    DaytonaSandboxError,
    DaytonaSandboxLaunchError,
    DaytonaSandboxService,
)
from daytona_demo.schemas import DaytonaSandboxLaunchRequest


class FakeImage:
    def __init__(self, base_image: str) -> None:
        self.base_image = base_image
        self.commands: list[str] = []
        self.workdir_path: str | None = None

    @classmethod
    def base(cls, base_image: str) -> "FakeImage":
        return cls(base_image)

    def dockerfile_commands(self, commands: list[str]) -> "FakeImage":
        self.commands.extend(commands)
        return self

    def workdir(self, path: str) -> "FakeImage":
        self.workdir_path = path
        return self


class FakeCreateSandboxFromImageParams:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs


class FakeCreateSandboxFromSnapshotParams:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs


class FakeResources:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs


class FakeProcess:
    def __init__(self, *, wait_result: str = "") -> None:
        self.calls: list[dict] = []
        self.wait_result = wait_result

    def exec(self, command: str, cwd=None, env=None, timeout=None):
        self.calls.append(
            {
                "command": command,
                "cwd": cwd,
                "env": env,
                "timeout": timeout,
            }
        )
        if "git clone" in command:
            return SimpleNamespace(exit_code=0, result="cloned")
        if command == "npm install":
            return SimpleNamespace(exit_code=0, result="installed")
        if "setsid -f bash -lc" in command and "npm run dev" in command:
            return SimpleNamespace(exit_code=0, result="")
        if "curl -fsS --max-time 2 http://127.0.0.1:3000/" in command:
            return SimpleNamespace(exit_code=0, result=self.wait_result)
        if "tail -n 25" in command and "/tmp/hobbes-demo*.log" in command:
            return SimpleNamespace(exit_code=0, result="server log output")
        return SimpleNamespace(exit_code=0, result="")


class FakeSandbox:
    def __init__(self) -> None:
        self.id = "sandbox-123"
        self.name = "hobbes-demo-test"
        self.state = "started"
        self.labels = {
            LABEL_ORGANIZATION_ID: "org-123",
            LABEL_PORT: "3000",
        }
        self.process = FakeProcess()
        self.started = False
        self.stopped = False
        self.deleted = False
        self.snapshots: list[dict] = []

    def create_signed_preview_url(self, port: int, expires_in_seconds: int):
        return SimpleNamespace(
            url=f"https://{port}-signed-preview.daytona.test",
            token="preview-token",
            expires_in_seconds=expires_in_seconds,
        )

    def start(self, timeout: int = 60):
        self.started = True
        self.state = "started"

    def stop(self, timeout: int = 60):
        self.stopped = True
        self.state = "stopped"

    def delete(self, timeout: int = 60):
        self.deleted = True

    def _experimental_create_snapshot(self, name: str, timeout: int = 60):
        self.snapshots.append({"name": name, "timeout": timeout})


class FakeDaytonaClient:
    def __init__(self, sandbox: FakeSandbox) -> None:
        self.sandbox = sandbox
        self.create_calls: list[dict] = []
        self.get_calls: list[str] = []

    def create(self, params, timeout: int = 60, on_snapshot_create_logs=None):
        self.create_calls.append(
            {
                "params": params,
                "timeout": timeout,
            }
        )
        return self.sandbox

    def get(self, sandbox_id: str):
        self.get_calls.append(sandbox_id)
        return self.sandbox


def build_service(sandbox: FakeSandbox):
    client = FakeDaytonaClient(sandbox)
    sdk = SimpleNamespace(
        CreateSandboxFromImageParams=FakeCreateSandboxFromImageParams,
        CreateSandboxFromSnapshotParams=FakeCreateSandboxFromSnapshotParams,
        Image=FakeImage,
        Resources=FakeResources,
    )
    service = DaytonaSandboxService(
        sdk_loader=lambda: sdk,
        client_factory=lambda: client,
    )
    return service, client


def test_launch_request_accepts_ssh_style_repo_urls() -> None:
    request = DaytonaSandboxLaunchRequest(
        organization_id="org-123",
        repositories=[
            {
                "name": "backend",
                "repo_url": "git@github.com:acme/backend.git",
            }
        ],
        services=[
            {
                "name": "backend",
                "command": "uv run uvicorn main:app --host 0.0.0.0 --port 8000",
                "port": 8000,
            }
        ],
    )

    assert request.repositories[0].repo_url == "git@github.com:acme/backend.git"


def test_launch_request_accepts_repository_ssh_auth() -> None:
    request = DaytonaSandboxLaunchRequest(
        organization_id="org-123",
        repositories=[
            {
                "name": "platform",
                "repo_url": "git@github.com:HiHobbes/hobbesPlatform.git",
                "auth": {
                    "type": "ssh_key",
                    "private_key": "-----BEGIN OPENSSH PRIVATE KEY-----\ntest\n-----END OPENSSH PRIVATE KEY-----",
                },
            }
        ],
        services=[
            {
                "name": "platform",
                "command": "npm run dev -- --host 0.0.0.0",
                "port": 3000,
            }
        ],
    )

    assert request.repositories[0].auth
    assert request.repositories[0].auth.type == "ssh_key"


def test_launch_request_accepts_repository_github_token_auth() -> None:
    request = DaytonaSandboxLaunchRequest(
        organization_id="org-123",
        repositories=[
            {
                "name": "platform",
                "repo_url": "https://github.com/HiHobbes/hobbesPlatform.git",
                "auth": {
                    "type": "github_token",
                    "token": "github_pat_test",
                },
            }
        ],
        services=[
            {
                "name": "platform",
                "command": "npm run dev -- --host 0.0.0.0",
                "port": 3000,
            }
        ],
    )

    assert request.repositories[0].auth
    assert request.repositories[0].auth.type == "github_token"


def test_service_config_normalizes_readiness_path() -> None:
    request = DaytonaSandboxLaunchRequest(
        organization_id="org-123",
        repositories=[
            {
                "name": "backend",
                "repo_url": "https://github.com/HiHobbes/hobbesBackend.git",
            }
        ],
        services=[
            {
                "name": "backend",
                "command": "uv run python -m uvicorn main:app --host 0.0.0.0 --port 8000",
                "port": 8000,
                "readiness_path": "health",
            }
        ],
    )

    assert request.services[0].readiness_path == "/health"




@pytest.mark.asyncio
async def test_launch_from_repo_returns_preview_and_summary() -> None:
    sandbox = FakeSandbox()
    service, client = build_service(sandbox)

    summary, preview = await service.launch_from_repo(
        organization_id="org-123",
        repo_url="https://github.com/acme/demo-app",
        branch="main",
        start_command="npm run dev",
        install_command="npm install",
        root_dir="frontend",
        port=3000,
    )

    assert summary.sandbox_id == "sandbox-123"
    assert summary.organization_id == "org-123"
    assert summary.metadata["services"][0]["cwd"] == "app/frontend"
    assert preview.url == "https://3000-signed-preview.daytona.test"
    assert preview.service_name == "app"

    assert client.create_calls
    params = client.create_calls[0]["params"]
    assert params.kwargs["labels"][LABEL_ORGANIZATION_ID] == "org-123"
    assert params.kwargs["labels"][LABEL_PORT] == "3000"

    commands = [call["command"] for call in sandbox.process.calls]
    assert any("git clone" in command for command in commands)
    assert any(command == "npm install" for command in commands)
    assert any("setsid -f bash -lc" in command and "npm run dev" in command for command in commands)
    assert any("curl -fsS --max-time 2 http://127.0.0.1:3000/" in command for command in commands)


@pytest.mark.asyncio
async def test_launch_from_config_supports_multiple_repos_env_files_and_services() -> None:
    sandbox = FakeSandbox()
    service, client = build_service(sandbox)

    summary, previews = await service.launch_from_config(
        organization_id="org-123",
        repositories=[
            {
                "name": "backend",
                "repo_url": "https://github.com/acme/backend",
                "branch": "main",
                "path": "backend",
                "shallow_clone": True,
            },
            {
                "name": "frontend",
                "repo_url": "git@github.com:acme/frontend.git",
                "branch": "main",
                "path": "frontend",
                "shallow_clone": True,
                "auth": {
                    "type": "ssh_key",
                    "private_key": "-----BEGIN OPENSSH PRIVATE KEY-----\ntest\n-----END OPENSSH PRIVATE KEY-----",
                    "known_hosts": "github.com ssh-ed25519 test",
                },
            },
        ],
        env_files=[
            {
                "path": "backend/.env",
                "variables": {
                    "DATABASE_URL": "postgres://example",
                    "ANTHROPIC_API_KEY": "test-key",
                },
            }
        ],
        setup_steps=[
            {
                "name": "backend install",
                "command": "uv sync",
                "cwd": "backend",
                "timeout_seconds": 1800,
            },
            {
                "name": "frontend install",
                "command": "npm install",
                "cwd": "frontend",
                "timeout_seconds": 1800,
            },
        ],
        services=[
            {
                "name": "backend",
                "command": "uv run uvicorn main:app --host 0.0.0.0 --port 8000",
                "cwd": "backend",
                "port": 8000,
                "preview": False,
            },
            {
                "name": "frontend",
                "command": "npm install && npm run dev -- --host 0.0.0.0",
                "cwd": "frontend",
                "port": 3000,
                "preview": True,
                "primary": True,
            },
        ],
        resources={"cpu": 4, "memory": 8, "disk": 10},
        env_vars={"ENV": "demo"},
    )

    assert summary.metadata["repositories"][0]["path"] == "backend"
    assert summary.metadata["services"][1]["name"] == "frontend"
    assert summary.metadata["timing"]["service_readiness_mode"] == "parallel"
    assert {item["status"] for item in summary.metadata["timing"]["service_readiness"]} == {"ready"}
    assert len(previews) == 1
    assert previews[0].service_name == "frontend"
    assert previews[0].port == 3000

    params = client.create_calls[0]["params"]
    assert params.kwargs["labels"][LABEL_PORT] == "3000"
    assert params.kwargs["labels"][LABEL_PREVIEW_PORTS] == "3000"
    assert params.kwargs["resources"].kwargs == {"cpu": 4, "memory": 8, "disk": 10}

    calls = sandbox.process.calls
    assert summary.metadata["repositories"][1]["auth_type"] == "ssh_key"
    assert "private_key" not in str(summary.metadata)
    assert sum(1 for call in calls if "git clone" in call["command"]) == 2
    assert any("hobbes-git-frontend" in call["command"] for call in calls)
    assert any(
        call["env"] and "GIT_SSH_COMMAND" in call["env"]
        for call in calls
        if "git clone" in call["command"] and "frontend" in call["command"]
    )
    assert any("base64 -d >> /workspace/backend/.env" in call["command"] for call in calls)
    assert any(call["command"] == "uv sync" and call["cwd"] == "/workspace/backend" for call in calls)
    assert any("setsid -f bash -lc" in call["command"] and "uv run uvicorn" in call["command"] for call in calls)
    assert any(
        "setsid -f bash -lc" in call["command"]
        and "npm install && npm run dev -- --host 0.0.0.0" in call["command"]
        for call in calls
    )
    assert not any("exec npm install &&" in call["command"] for call in calls)


@pytest.mark.asyncio
async def test_launch_from_config_can_start_from_snapshot_without_setup() -> None:
    sandbox = FakeSandbox()
    service, client = build_service(sandbox)

    summary, previews = await service.launch_from_config(
        organization_id="org-123",
        repositories=[
            {
                "name": "frontend",
                "repo_url": "https://github.com/acme/frontend",
                "branch": "main",
                "path": "frontend",
            }
        ],
        env_files=[
            {
                "path": "frontend/.env.local",
                "variables": {"VITE_API_BASE_URL": "__HOBBES_SAME_ORIGIN__"},
            }
        ],
        file_overlays=[
            {
                "path": "backend/backend/scripts/seed_database.py",
                "content": "print('patched seed')\n",
            }
        ],
        setup_steps=[
            {
                "name": "install frontend",
                "command": "npm install",
                "cwd": "frontend",
            }
        ],
        snapshot_setup_steps=[
            {
                "name": "start postgres",
                "command": "service postgresql start",
                "cwd": "backend",
            }
        ],
        services=[
            {
                "name": "frontend",
                "command": "npm run dev -- --host 0.0.0.0",
                "cwd": "frontend",
                "port": 3000,
                "preview": True,
                "primary": True,
            }
        ],
        snapshot_id="hobbes-prepared-snapshot",
    )

    params = client.create_calls[0]["params"]
    assert isinstance(params, FakeCreateSandboxFromSnapshotParams)
    assert params.kwargs["snapshot"] == "hobbes-prepared-snapshot"
    assert summary.metadata["launch_mode"] == "snapshot"
    assert summary.metadata["snapshot_id"] == "hobbes-prepared-snapshot"
    assert summary.metadata["setup_skipped"] is True
    assert summary.metadata["timing"]["setup_steps"][0]["status"] == "skipped"
    assert summary.metadata["timing"]["file_overlay_seconds"] == 0
    assert summary.metadata["timing"]["file_overlays"][0]["status"] == "skipped"
    assert summary.metadata["timing"]["snapshot_setup_steps"][0]["name"] == "start postgres"
    assert summary.metadata["timing"]["snapshot_setup_steps"][0]["status"] == "completed"
    assert len(previews) == 1

    commands = [call["command"] for call in sandbox.process.calls]
    assert not any("git clone" in command for command in commands)
    assert not any(command == "npm install" for command in commands)
    assert not any("patched seed" in command for command in commands)
    assert any(command == "service postgresql start" for command in commands)
    assert any("base64 -d >> /workspace/frontend/.env.local" in command for command in commands)
    assert any("setsid -f bash -lc" in command and "npm run dev" in command for command in commands)


@pytest.mark.asyncio
async def test_prepare_snapshot_from_config_runs_setup_then_snapshots() -> None:
    sandbox = FakeSandbox()
    service, client = build_service(sandbox)

    prepared = await service.prepare_snapshot_from_config(
        organization_id="org-123",
        repositories=[
            {
                "name": "frontend",
                "repo_url": "https://github.com/acme/frontend",
                "branch": "main",
                "path": "frontend",
            }
        ],
        env_files=[
            {
                "path": "frontend/.env.local",
                "variables": {"VITE_API_BASE_URL": "__HOBBES_SAME_ORIGIN__"},
            }
        ],
        file_overlays=[
            {
                "path": "backend/backend/scripts/seed_database.py",
                "content": "print('patched seed')\n",
            }
        ],
        setup_steps=[
            {
                "name": "install frontend",
                "command": "npm install",
                "cwd": "frontend",
            }
        ],
        services=[
            {
                "name": "frontend",
                "command": "npm run dev -- --host 0.0.0.0",
                "cwd": "frontend",
                "port": 3000,
                "preview": True,
                "primary": True,
            }
        ],
        snapshot_name="hobbes-prepared-snapshot",
        snapshot_timeout_seconds=1200,
    )

    params = client.create_calls[0]["params"]
    assert isinstance(params, FakeCreateSandboxFromImageParams)
    assert prepared.snapshot_name == "hobbes-prepared-snapshot"
    assert prepared.metadata["launch_mode"] == "prepare"
    assert prepared.metadata["snapshot_name"] == "hobbes-prepared-snapshot"
    assert prepared.metadata["timing"]["snapshot_create_seconds"] >= 0
    assert sandbox.snapshots == [{"name": "hobbes-prepared-snapshot", "timeout": 1200}]
    assert sandbox.deleted is True

    commands = [call["command"] for call in sandbox.process.calls]
    assert any("git clone" in command for command in commands)
    assert any(command == "npm install" for command in commands)
    assert any("base64 -d >> /workspace/frontend/.env.local" in command for command in commands)
    assert any("base64 -d >> /workspace/backend/backend/scripts/seed_database.py" in command for command in commands)


@pytest.mark.asyncio
async def test_prepare_snapshot_from_config_can_start_from_base_snapshot() -> None:
    sandbox = FakeSandbox()
    service, client = build_service(sandbox)

    prepared = await service.prepare_snapshot_from_config(
        organization_id="org-123",
        repositories=[
            {
                "name": "frontend",
                "repo_url": "https://github.com/acme/frontend",
                "branch": "main",
                "path": "frontend",
            }
        ],
        env_files=[],
        file_overlays=[],
        setup_steps=[
            {
                "name": "install frontend",
                "command": "npm install",
                "cwd": "frontend",
            }
        ],
        services=[],
        snapshot_name="hobbes-prepared-snapshot",
        base_snapshot_id="hobbes-runtime-playwright",
    )

    params = client.create_calls[0]["params"]
    assert isinstance(params, FakeCreateSandboxFromSnapshotParams)
    assert params.kwargs["snapshot"] == "hobbes-runtime-playwright"
    assert "image" not in params.kwargs
    assert "resources" not in params.kwargs
    assert prepared.metadata["base_snapshot_id"] == "hobbes-runtime-playwright"
    assert prepared.metadata["timing"]["base_snapshot_id"] == "hobbes-runtime-playwright"
    commands = [call["command"] for call in sandbox.process.calls]
    assert not any("setsid -f bash -lc" in command and "npm run dev" in command for command in commands)


@pytest.mark.asyncio
async def test_launch_from_config_supports_github_token_auth_without_token_in_command() -> None:
    sandbox = FakeSandbox()
    service, _ = build_service(sandbox)

    summary, previews = await service.launch_from_config(
        organization_id="org-123",
        repositories=[
            {
                "name": "platform",
                "repo_url": "https://github.com/HiHobbes/hobbesPlatform.git",
                "path": "platform",
                "auth": {
                    "type": "github_token",
                    "token": "github_pat_test",
                },
            }
        ],
        env_files=[],
        setup_steps=[],
        services=[
            {
                "name": "platform",
                "command": "npm run dev -- --host 0.0.0.0",
                "cwd": "platform",
                "port": 3000,
                "preview": True,
                "primary": True,
            }
        ],
    )

    assert len(previews) == 1
    assert summary.metadata["repositories"][0]["auth_type"] == "github_token"
    assert "github_pat_test" not in str(summary.metadata)
    assert not any("github_pat_test" in call["command"] for call in sandbox.process.calls)
    clone_call = next(call for call in sandbox.process.calls if "git clone" in call["command"])
    assert clone_call["env"]["GIT_ASKPASS"] == "/tmp/hobbes-git-askpass-platform.sh"
    assert clone_call["env"]["GIT_PASSWORD"] == "github_pat_test"



@pytest.mark.asyncio
async def test_launch_from_repo_raises_when_install_fails(monkeypatch) -> None:
    monkeypatch.delenv("DAYTONA_DEMO_KEEP_FAILED_SANDBOX", raising=False)
    sandbox = FakeSandbox()
    original_exec = sandbox.process.exec

    def failing_exec(command: str, cwd=None, env=None, timeout=None):
        if command == "npm install":
            return SimpleNamespace(exit_code=1, result="npm failed")
        return original_exec(command, cwd=cwd, env=env, timeout=timeout)

    sandbox.process.exec = failing_exec  # type: ignore[method-assign]
    service, _ = build_service(sandbox)

    with pytest.raises(DaytonaSandboxError, match="Setup step failed: install"):
        await service.launch_from_repo(
            organization_id="org-123",
            repo_url="https://github.com/acme/demo-app",
            start_command="npm run dev",
            install_command="npm install",
            port=3000,
        )
    assert sandbox.deleted is True


@pytest.mark.asyncio
async def test_launch_from_config_can_keep_failed_sandbox_for_repair() -> None:
    sandbox = FakeSandbox()
    original_exec = sandbox.process.exec

    def failing_exec(command: str, cwd=None, env=None, timeout=None):
        if command == "npm install":
            return SimpleNamespace(exit_code=1, result="npm failed")
        return original_exec(command, cwd=cwd, env=env, timeout=timeout)

    sandbox.process.exec = failing_exec  # type: ignore[method-assign]
    service, _ = build_service(sandbox)

    with pytest.raises(DaytonaSandboxLaunchError) as exc_info:
        await service.launch_from_config(
            organization_id="org-123",
            repositories=[
                {
                    "name": "app",
                    "repo_url": "https://github.com/acme/demo-app",
                    "path": "app",
                    "shallow_clone": True,
                }
            ],
            env_files=[],
            setup_steps=[
                {
                    "name": "install",
                    "command": "npm install",
                    "cwd": "app",
                    "timeout_seconds": 1800,
                }
            ],
            services=[
                {
                    "name": "app",
                    "command": "npm run dev",
                    "cwd": "app",
                    "port": 3000,
                }
            ],
            keep_failed_sandbox=True,
        )

    assert sandbox.deleted is False
    assert exc_info.value.sandbox is not None
    assert exc_info.value.sandbox.sandbox_id == "sandbox-123"
    assert exc_info.value.sandbox.metadata["launch_failed"] is True
    assert exc_info.value.sandbox.metadata["failure_error"].startswith("Setup step failed: install")


@pytest.mark.asyncio
async def test_launch_wraps_sdk_exec_errors() -> None:
    sandbox = FakeSandbox()
    original_exec = sandbox.process.exec

    def failing_exec(command: str, cwd=None, env=None, timeout=None):
        if "curl -fsS --max-time 2 http://127.0.0.1:3000/" in command:
            raise RuntimeError("Failed to execute command:")
        return original_exec(command, cwd=cwd, env=env, timeout=timeout)

    sandbox.process.exec = failing_exec  # type: ignore[method-assign]
    service, _ = build_service(sandbox)

    with pytest.raises(
        DaytonaSandboxError,
        match="Service app never started listening on port 3000",
    ):
        await service.launch_from_repo(
            organization_id="org-123",
            repo_url="https://github.com/acme/demo-app",
            start_command="npm run dev",
            port=3000,
        )


@pytest.mark.asyncio
async def test_stop_and_delete_round_trip_through_client() -> None:
    sandbox = FakeSandbox()
    service, client = build_service(sandbox)

    stopped = await service.stop_sandbox("sandbox-123")
    assert stopped.state == "stopped"
    assert sandbox.stopped is True

    logs = await service.tail_logs("sandbox-123", lines=25)
    assert logs == "server log output"

    await service.delete_sandbox("sandbox-123")
    assert sandbox.deleted is True
    assert client.get_calls.count("sandbox-123") >= 3
