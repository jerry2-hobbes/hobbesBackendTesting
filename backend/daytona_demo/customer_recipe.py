"""Typed customer demo recipe contract for Daytona-backed sandboxes."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def _normalize_workspace_path(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip().strip("/")
    if not stripped:
        return None
    parts = [part for part in stripped.split("/") if part]
    if any(part in {".", ".."} for part in parts):
        raise ValueError("Path must stay within the sandbox workspace.")
    return "/".join(parts)


class CustomerDemoRepositorySpec(BaseModel):
    """Source repository checked out into the Daytona workspace."""

    name: str = Field(..., min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    repo_url: str = Field(..., min_length=1)
    branch: str | None = None
    path: str | None = None
    shallow_clone: bool = True

    @field_validator("repo_url")
    @classmethod
    def _strip_repo_url(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("repo_url is required.")
        return stripped

    @field_validator("branch")
    @classmethod
    def _strip_branch(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str | None) -> str | None:
        return _normalize_workspace_path(value)


class CustomerDemoEnvFileSpec(BaseModel):
    """Environment file written into a checked out workspace path."""

    path: str
    variables: dict[str, str] = Field(default_factory=dict)
    content: str | None = None

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        normalized = _normalize_workspace_path(value)
        if not normalized:
            raise ValueError("path is required.")
        return normalized


class CustomerDemoSetupStepSpec(BaseModel):
    """Setup command executed before services are started."""

    name: str | None = None
    command: str = Field(..., min_length=1)
    cwd: str | None = None
    env_vars: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = Field(1800, ge=1, le=4 * 60 * 60)
    agent_remediation: bool | None = None

    @field_validator("cwd")
    @classmethod
    def _validate_cwd(cls, value: str | None) -> str | None:
        return _normalize_workspace_path(value)


class CustomerDemoServiceSpec(BaseModel):
    """Long-running service process exposed from the sandbox."""

    name: str = Field(..., min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    command: str = Field(..., min_length=1)
    cwd: str | None = None
    port: int = Field(..., ge=1, le=65535)
    readiness_path: str = "/"
    env_vars: dict[str, str] = Field(default_factory=dict)
    readiness_timeout_seconds: int = Field(180, ge=1, le=1800)
    preview: bool = True
    primary: bool = False

    @field_validator("cwd")
    @classmethod
    def _validate_cwd(cls, value: str | None) -> str | None:
        return _normalize_workspace_path(value)

    @field_validator("readiness_path")
    @classmethod
    def _validate_readiness_path(cls, value: str) -> str:
        stripped = value.strip() or "/"
        if not stripped.startswith("/"):
            stripped = f"/{stripped}"
        if any(part in {".", ".."} for part in stripped.split("/")):
            raise ValueError("readiness_path must stay within the service root.")
        return stripped


class CustomerDemoResourcesSpec(BaseModel):
    cpu: int = Field(..., ge=1)
    memory: int = Field(..., ge=1)
    disk: int = Field(..., ge=1)


class CustomerDemoOverlaySourceSpec(BaseModel):
    """Local files copied into cloned repos while preparing a demo sandbox."""

    source_root: str = Field(
        ".",
        description="Local source root, relative to the backend package root unless absolute.",
    )
    destination_root: str = Field(..., description="Workspace-relative destination prefix.")
    files: list[str] = Field(default_factory=list)
    tree_paths: list[str] = Field(default_factory=list)

    @field_validator("source_root")
    @classmethod
    def _validate_source_root(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("source_root is required.")
        return stripped.rstrip("/") or "/"

    @field_validator("destination_root")
    @classmethod
    def _validate_destination_root(cls, value: str) -> str:
        normalized = _normalize_workspace_path(value)
        if not normalized:
            raise ValueError("destination_root is required.")
        return normalized

    @field_validator("files", "tree_paths")
    @classmethod
    def _validate_relative_paths(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for item in value:
            path = _normalize_workspace_path(item)
            if not path:
                raise ValueError("overlay paths must be non-empty relative paths.")
            normalized.append(path)
        return normalized


class CustomerDemoSnapshotSpec(BaseModel):
    setup_steps: list[CustomerDemoSetupStepSpec] = Field(default_factory=list)
    prepared_snapshot_id_env: str | None = None
    base_snapshot_id_env: str | None = None
    skip_setup_when_prepared: bool = True


class CustomerDemoWidgetSpec(BaseModel):
    launch_paths: list[str] = Field(default_factory=list)
    sandbox_routes: list[str] = Field(default_factory=list)
    content_title: str | None = None
    ai_context: str | None = None
    allowed_actions: list[str] = Field(default_factory=list)


class CustomerDemoAgentSpec(BaseModel):
    persona: str | None = None
    route_map: list[str] = Field(default_factory=list)
    demo_tracks: list[str] = Field(default_factory=list)
    suggested_questions: list[str] = Field(default_factory=list)
    safe_actions: list[str] = Field(default_factory=list)


class CustomerDemoSpec(BaseModel):
    credentials: dict[str, str] = Field(default_factory=dict)
    routes: list[str] = Field(default_factory=list)
    demo_surfaces: list[str] = Field(default_factory=list)
    safe_actions: list[str] = Field(default_factory=list)
    assets: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CustomerDemoRecipe(BaseModel):
    """Declarative recipe for a customer-specific demo sandbox."""

    id: str = Field(..., min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    customer_key: str = Field(..., min_length=1)
    display_name: str = Field(..., min_length=1)
    version: str = Field(..., min_length=1)
    status: Literal[
        "draft",
        "pending_review",
        "approved",
        "verified",
        "active",
        "archived",
    ] = "draft"
    organization_id: str | None = None
    repositories: list[CustomerDemoRepositorySpec]
    file_overlay_sources: list[CustomerDemoOverlaySourceSpec] = Field(default_factory=list)
    env_files: list[CustomerDemoEnvFileSpec] = Field(default_factory=list)
    setup_steps: list[CustomerDemoSetupStepSpec] = Field(default_factory=list)
    snapshot: CustomerDemoSnapshotSpec = Field(default_factory=CustomerDemoSnapshotSpec)
    services: list[CustomerDemoServiceSpec] = Field(default_factory=list)
    env_vars: dict[str, str] = Field(default_factory=dict)
    name: str | None = None
    base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble"
    resources: CustomerDemoResourcesSpec
    language: str = "javascript"
    preview_expires_in_seconds: int = Field(3600, ge=60, le=24 * 60 * 60)
    public: bool = True
    create_timeout_seconds: int = Field(300, ge=10, le=1800)
    demo: CustomerDemoSpec = Field(default_factory=CustomerDemoSpec)
    widget: CustomerDemoWidgetSpec = Field(default_factory=CustomerDemoWidgetSpec)
    agent: CustomerDemoAgentSpec = Field(default_factory=CustomerDemoAgentSpec)
    approvals: list[str] = Field(default_factory=list)

    @field_validator("repositories")
    @classmethod
    def _validate_repositories(
        cls,
        value: list[CustomerDemoRepositorySpec],
    ) -> list[CustomerDemoRepositorySpec]:
        if not value:
            raise ValueError("at least one repository is required.")
        return value
