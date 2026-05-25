"""Schemas for the experimental Daytona demo sandbox API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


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


class DaytonaRepositoryConfig(BaseModel):
    name: str = Field(..., min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    repo_url: str = Field(..., min_length=1)
    branch: str | None = None
    path: str | None = Field(
        None,
        description="Relative path under /workspace. Defaults to the repository name.",
    )
    shallow_clone: bool = True
    auth: "DaytonaRepositoryAuthConfig | None" = None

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


class DaytonaRepositoryAuthConfig(BaseModel):
    type: Literal["ssh_key", "github_token"] = "ssh_key"
    private_key: str | None = Field(None, min_length=1)
    token: str | None = Field(
        None,
        min_length=1,
        description="GitHub App installation token or other short-lived GitHub HTTPS token.",
    )
    username: str = "x-access-token"
    known_hosts: str | None = None

    @model_validator(mode="after")
    def _validate_auth_material(self):
        if self.type == "ssh_key" and not self.private_key:
            raise ValueError("private_key is required for ssh_key auth.")
        if self.type == "github_token" and not self.token:
            raise ValueError("token is required for github_token auth.")
        return self

    @field_validator("private_key", "token", "known_hosts", "username")
    @classmethod
    def _strip_auth_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class DaytonaEnvFileConfig(BaseModel):
    path: str = Field(..., description="Relative path under /workspace.")
    variables: dict[str, str] = Field(default_factory=dict)
    content: str | None = Field(
        None,
        description="Optional full file content. When provided, variables are appended after it.",
    )

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        normalized = _normalize_workspace_path(value)
        if not normalized:
            raise ValueError("path is required.")
        return normalized


class DaytonaSetupStepConfig(BaseModel):
    name: str | None = None
    command: str = Field(..., min_length=1)
    cwd: str | None = Field(None, description="Relative path under /workspace.")
    env_vars: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = Field(1800, ge=1, le=4 * 60 * 60)

    @field_validator("cwd")
    @classmethod
    def _validate_cwd(cls, value: str | None) -> str | None:
        return _normalize_workspace_path(value)


class DaytonaServiceConfig(BaseModel):
    name: str = Field(..., min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    command: str = Field(..., min_length=1)
    cwd: str | None = Field(None, description="Relative path under /workspace.")
    port: int = Field(..., ge=3000, le=9999)
    readiness_path: str = Field(
        "/",
        description="HTTP path on localhost used for readiness checks.",
    )
    env_vars: dict[str, str] = Field(default_factory=dict)
    readiness_timeout_seconds: int = Field(180, ge=10, le=1800)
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


class DaytonaSandboxLaunchRequest(BaseModel):
    organization_id: str
    repo_url: str | None = Field(None, min_length=1)
    start_command: str | None = Field(None, min_length=1, description="Command that starts the app server.")
    install_command: str | None = Field(
        "npm install",
        description="Legacy single-app setup command. Prefer setup_steps for multi-service demos.",
    )
    branch: str | None = None
    root_dir: str | None = Field(
        None,
        description="Legacy single-app subdirectory. Prefer repository paths and service cwd values.",
    )
    port: int = Field(3000, ge=3000, le=9999)
    env_vars: dict[str, str] = Field(
        default_factory=dict,
        description="Global environment variables available to setup steps and services.",
    )
    repositories: list[DaytonaRepositoryConfig] = Field(default_factory=list)
    env_files: list[DaytonaEnvFileConfig] = Field(default_factory=list)
    setup_steps: list[DaytonaSetupStepConfig] = Field(default_factory=list)
    services: list[DaytonaServiceConfig] = Field(default_factory=list)
    name: str | None = Field(
        None,
        description="Optional Daytona sandbox name. Defaults to a generated Hobbes name.",
    )
    base_image: str = Field(
        "mcr.microsoft.com/playwright:v1.51.1-noble",
        description="Base image used to build the sandbox runtime.",
    )
    language: str = Field(
        "javascript",
        description="Daytona language hint for the sandbox image.",
    )
    auto_stop_interval_minutes: int = Field(60, ge=0)
    auto_archive_interval_minutes: int = Field(24 * 60, ge=0)
    auto_delete_interval_minutes: int = Field(-1, ge=-1)
    preview_expires_in_seconds: int = Field(3600, ge=60, le=24 * 60 * 60)
    public: bool = Field(
        True,
        description="Create a public Daytona sandbox so preview URLs can load inside the demo widget without Daytona login.",
    )
    create_timeout_seconds: int = Field(300, ge=10, le=1800)
    install_timeout_seconds: int = Field(1800, ge=1, le=4 * 60 * 60)
    startup_timeout_seconds: int = Field(180, ge=10, le=1800)

    @model_validator(mode="after")
    def _validate_launch_shape(self):
        if self.repositories or self.services or self.setup_steps or self.env_files:
            if not self.repositories:
                raise ValueError("repositories is required when using multi-service launch config.")
            if not self.services:
                raise ValueError("services is required when using multi-service launch config.")
            return self

        if not self.repo_url:
            raise ValueError("repo_url is required for legacy single-app launches.")
        if not self.start_command:
            raise ValueError("start_command is required for legacy single-app launches.")
        return self

    @field_validator("repo_url", "branch", "name")
    @classmethod
    def _strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("language")
    @classmethod
    def _strip_language(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("language is required.")
        return stripped

    @field_validator("root_dir")
    @classmethod
    def _validate_root_dir(cls, value: str | None) -> str | None:
        return _normalize_workspace_path(value)


class DaytonaSandboxAccessRequest(BaseModel):
    organization_id: str


class DaytonaSandboxPreviewRequest(BaseModel):
    organization_id: str
    port: int = Field(..., ge=3000, le=9999)
    expires_in_seconds: int = Field(3600, ge=60, le=24 * 60 * 60)


class DaytonaSandboxPreviewResponse(BaseModel):
    url: str
    expires_in_seconds: int
    service_name: str | None = None
    port: int | None = None
    warning_page_expected: bool = True


class DaytonaSandboxResponse(BaseModel):
    sandbox_id: str
    name: str | None = None
    state: str | None = None
    organization_id: str
    labels: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    preview: DaytonaSandboxPreviewResponse | None = None
    previews: list[DaytonaSandboxPreviewResponse] = Field(default_factory=list)


class DaytonaSandboxLogsResponse(BaseModel):
    sandbox_id: str
    logs: str


class HobbesRepoAnalyzeRequest(BaseModel):
    organization_id: str | None = None
    local_repo_path: str | None = Field(
        None,
        description="Local repository path on the backend host to inspect for hobbes.config.ts or package metadata.",
    )
    config_content: str | None = Field(
        None,
        description="Optional hobbes.config.ts content to parse without reading a local path.",
    )

    @model_validator(mode="after")
    def _validate_source(self):
        if not self.local_repo_path and not self.config_content:
            raise ValueError("local_repo_path or config_content is required.")
        return self

    @field_validator("local_repo_path", "config_content")
    @classmethod
    def _strip_optional_source_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class HobbesRepoAnalyzeResponse(BaseModel):
    source: str
    config: dict[str, Any]
    detected: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class HobbesRepoSandboxLaunchRequest(BaseModel):
    organization_id: str
    repo_url: str = Field(..., min_length=1)
    branch: str | None = None
    config: dict[str, Any] | None = Field(
        None,
        description="Parsed Hobbes config object. If omitted, config_content must be supplied.",
    )
    config_content: str | None = Field(
        None,
        description="Raw hobbes.config.ts content to parse server-side.",
    )
    package_manager: Literal["npm", "pnpm", "yarn"] = "npm"
    name: str | None = None
    base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble"
    preview_expires_in_seconds: int = Field(3600, ge=60, le=24 * 60 * 60)
    public: bool = True
    create_timeout_seconds: int = Field(300, ge=10, le=1800)

    @model_validator(mode="after")
    def _validate_config_source(self):
        if self.config is None and not self.config_content:
            raise ValueError("config or config_content is required.")
        return self

    @field_validator("repo_url", "branch", "name", "config_content")
    @classmethod
    def _strip_optional_launch_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class HobbesRepoDemoRecipeCreateRequest(BaseModel):
    organization_id: str
    name: str = Field(..., min_length=1, max_length=200)
    repo_provider: Literal["github"] = "github"
    repo_url: str = Field(..., min_length=1)
    repo_full_name: str | None = None
    github_installation_id: str | int | None = None
    github_repository_id: str | int | None = None
    branch: str | None = None
    root_dir: str | None = Field(
        None,
        description="Optional repo root used during analysis; launch cwd values still come from config.",
    )
    config: dict[str, Any] | None = Field(
        None,
        description="Parsed Hobbes config object.",
    )
    config_content: str | None = Field(
        None,
        description="Raw hobbes.config.ts content to parse server-side.",
    )
    package_manager: Literal["npm", "pnpm", "yarn"] = "npm"
    env_template: dict[str, str] = Field(default_factory=dict)
    demo: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_config_source(self):
        if self.config is None and not self.config_content:
            raise ValueError("config or config_content is required.")
        return self

    @field_validator("name", "repo_url", "repo_full_name", "branch", "root_dir")
    @classmethod
    def _strip_optional_recipe_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class HobbesRepoDemoRecipeVerifyRequest(BaseModel):
    organization_id: str
    preview_expires_in_seconds: int = Field(3600, ge=60, le=24 * 60 * 60)
    public: bool = True
    create_timeout_seconds: int = Field(300, ge=10, le=1800)
    base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble"


class HobbesRepoDemoRecipeLaunchRequest(BaseModel):
    organization_id: str
    preview_expires_in_seconds: int = Field(3600, ge=60, le=24 * 60 * 60)
    public: bool = True
    create_timeout_seconds: int = Field(300, ge=10, le=1800)
    base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble"
    require_verified: bool = True


class HobbesRepoDemoRecipeResponse(BaseModel):
    id: str
    organization_id: str
    created_by_user_id: str | None = None
    name: str
    repo_provider: str = "github"
    repo_url: str
    repo_full_name: str | None = None
    github_installation_id: str | None = None
    github_repository_id: str | None = None
    branch: str | None = None
    root_dir: str | None = None
    package_manager: str
    config: dict[str, Any]
    env_template: dict[str, str] = Field(default_factory=dict)
    demo: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    status: str
    last_verified_at: str | None = None
    verified_commit_sha: str | None = None
    verified_branch: str | None = None
    last_sandbox_id: str | None = None
    last_preview_url: str | None = None
    last_launch_metadata: dict[str, Any] | None = None
    last_error: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class HobbesRepoDemoRecipeVerifyResponse(BaseModel):
    recipe: HobbesRepoDemoRecipeResponse
    sandbox: DaytonaSandboxResponse | None = None


class HobbesRepoDemoRecipeLaunchResponse(BaseModel):
    recipe: HobbesRepoDemoRecipeResponse
    sandbox: DaytonaSandboxResponse


class HobbesRepoDemoRecipeIndexRequest(BaseModel):
    organization_id: str
    requested_by: str | None = None
    trigger: str = "repo_demo_recipe"
    target_ref: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("organization_id")
    @classmethod
    def _strip_required_index_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("organization_id is required.")
        return stripped

    @field_validator("requested_by", "trigger", "target_ref")
    @classmethod
    def _strip_optional_index_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class HobbesRepoDemoRecipeIndexResponse(BaseModel):
    recipe: HobbesRepoDemoRecipeResponse
    indexing_job: dict[str, Any]


DaytonaSandboxRunType = Literal["agent", "verification", "demo"]
DaytonaSandboxRunStatus = Literal[
    "queued",
    "creating",
    "running",
    "passed",
    "failed",
    "stopped",
    "expired",
    "deleted",
]


class DaytonaSandboxRunResponse(BaseModel):
    id: str
    organization_id: str
    recipe_id: str | None = None
    created_by_user_id: str | None = None
    run_type: DaytonaSandboxRunType
    status: DaytonaSandboxRunStatus
    candidate_id: str | None = None
    repo_index_id: str | None = None
    repo_url: str | None = None
    sandbox_id: str | None = None
    daytona_region: str | None = None
    preview_url: str | None = None
    preview_urls: list[dict[str, Any]] = Field(default_factory=list)
    launch_plan: dict[str, Any] = Field(default_factory=dict)
    checks: list[dict[str, Any]] = Field(default_factory=list)
    failure_bundle: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    started_at: str | None = None
    completed_at: str | None = None
    expires_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class HobbesRepoDemoRecipeCandidateRequest(BaseModel):
    organization_id: str
    force: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("organization_id")
    @classmethod
    def _strip_required_candidate_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("organization_id is required.")
        return stripped


class HobbesRepoDemoRecipeCandidateResponse(BaseModel):
    recipe: HobbesRepoDemoRecipeResponse
    recipe_candidate: dict[str, Any]


class HobbesRepoDemoRecipeCandidateVerifyRequest(BaseModel):
    organization_id: str
    candidate_id: str | None = None
    async_verification: bool = True
    preview_expires_in_seconds: int = Field(3600, ge=60, le=24 * 60 * 60)
    public: bool = True
    create_timeout_seconds: int = Field(300, ge=10, le=1800)
    base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble"

    @field_validator("organization_id")
    @classmethod
    def _strip_required_candidate_verify_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("organization_id is required.")
        return stripped

    @field_validator("candidate_id")
    @classmethod
    def _strip_optional_candidate_verify_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            return None
        return stripped


class HobbesRepoDemoRecipeCandidateVerifyResponse(BaseModel):
    recipe: HobbesRepoDemoRecipeResponse
    recipe_candidate: dict[str, Any]
    sandbox_verification: dict[str, Any]
    sandbox_run: DaytonaSandboxRunResponse | None = None
    sandbox: DaytonaSandboxResponse | None = None


class HobbesRepoDemoRecipeCandidateRepairBundleResponse(BaseModel):
    recipe: HobbesRepoDemoRecipeResponse
    recipe_candidate: dict[str, Any]
    sandbox_run: DaytonaSandboxRunResponse
    repair_bundle: dict[str, Any]


class HobbesRepoDemoRecipeCandidateRepairRequest(BaseModel):
    organization_id: str
    candidate_id: str | None = None
    sandbox_run_id: str | None = None
    force: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("organization_id")
    @classmethod
    def _strip_required_candidate_repair_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("organization_id is required.")
        return stripped

    @field_validator("candidate_id", "sandbox_run_id")
    @classmethod
    def _strip_optional_candidate_repair_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class HobbesRepoDemoRecipeCandidateRepairResponse(BaseModel):
    recipe: HobbesRepoDemoRecipeResponse
    recipe_candidate: dict[str, Any]
    sandbox_run: DaytonaSandboxRunResponse
    repair_bundle: dict[str, Any]
    repair_attempt: dict[str, Any]
    agent_response: dict[str, Any]


class HobbesRepoDemoRecipeCandidateRepairLoopRequest(BaseModel):
    organization_id: str
    candidate_id: str | None = None
    force: bool = False
    max_attempts: int = Field(3, ge=0, le=10)
    preview_expires_in_seconds: int = Field(3600, ge=60, le=24 * 60 * 60)
    public: bool = True
    create_timeout_seconds: int = Field(300, ge=10, le=1800)
    base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble"
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("organization_id")
    @classmethod
    def _strip_required_candidate_repair_loop_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("organization_id is required.")
        return stripped

    @field_validator("candidate_id")
    @classmethod
    def _strip_optional_candidate_repair_loop_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class HobbesRepoDemoRecipeCandidateRepairLoopResponse(BaseModel):
    recipe: HobbesRepoDemoRecipeResponse
    recipe_candidate: dict[str, Any]
    repair_loop: dict[str, Any]
    sandbox_run: DaytonaSandboxRunResponse | None = None


HobbesRepoDemoRecipeCandidateReviewDecision = Literal[
    "approved",
    "rejected",
    "needs_changes",
]


class HobbesRepoDemoRecipeCandidateReviewRequest(BaseModel):
    organization_id: str
    decision: HobbesRepoDemoRecipeCandidateReviewDecision
    candidate_id: str | None = None
    notes: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("organization_id")
    @classmethod
    def _strip_required_candidate_review_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("organization_id is required.")
        return stripped

    @field_validator("candidate_id", "notes")
    @classmethod
    def _strip_optional_candidate_review_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class HobbesRepoDemoRecipeCandidateReviewResponse(BaseModel):
    recipe: HobbesRepoDemoRecipeResponse
    recipe_candidate: dict[str, Any]
    review_entry: dict[str, Any]
    candidate_review: dict[str, Any]


class HobbesRepoDemoRecipeCandidatePromoteRequest(BaseModel):
    organization_id: str
    candidate_id: str | None = None

    @field_validator("organization_id")
    @classmethod
    def _strip_required_candidate_promote_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("organization_id is required.")
        return stripped

    @field_validator("candidate_id")
    @classmethod
    def _strip_optional_candidate_promote_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class HobbesRepoDemoRecipeCandidatePromoteResponse(BaseModel):
    recipe: HobbesRepoDemoRecipeResponse
    recipe_candidate: dict[str, Any]
    sandbox_verification: dict[str, Any]


CustomerDemoRecipeStatus = Literal[
    "draft",
    "pending_review",
    "approved",
    "verified",
    "active",
    "archived",
]


class CustomerDemoRecipeDraftCreateRequest(BaseModel):
    organization_id: str
    recipe_key: str = Field(..., min_length=1)
    customer_key: str = Field(..., min_length=1)
    display_name: str = Field(..., min_length=1)
    status: CustomerDemoRecipeStatus = "draft"
    metadata: dict[str, Any] = Field(default_factory=dict)
    recipe: dict[str, Any] | None = Field(
        None,
        description="Optional typed customer recipe JSON snapshot to version with the draft metadata.",
    )
    version_metadata: dict[str, Any] = Field(default_factory=dict)
    source: str | None = None
    change_summary: str | None = None

    @field_validator("organization_id", "recipe_key", "customer_key", "display_name")
    @classmethod
    def _strip_required_customer_recipe_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("field is required.")
        return stripped

    @field_validator("source", "change_summary")
    @classmethod
    def _strip_optional_customer_recipe_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class CustomerDemoRecipeDraftUpdateRequest(BaseModel):
    organization_id: str
    customer_key: str | None = None
    display_name: str | None = None
    status: CustomerDemoRecipeStatus | None = None
    metadata: dict[str, Any] | None = None

    @field_validator("organization_id")
    @classmethod
    def _strip_required_customer_recipe_update_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("organization_id is required.")
        return stripped

    @field_validator("customer_key", "display_name")
    @classmethod
    def _strip_optional_customer_recipe_update_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class CustomerDemoRecipeVersionCreateRequest(BaseModel):
    organization_id: str
    recipe: dict[str, Any]
    metadata: dict[str, Any] = Field(default_factory=dict)
    source: str | None = None
    change_summary: str | None = None

    @field_validator("organization_id")
    @classmethod
    def _strip_required_customer_recipe_version_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("organization_id is required.")
        return stripped

    @field_validator("source", "change_summary")
    @classmethod
    def _strip_optional_customer_recipe_version_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class CustomerDemoRecipeDraftResponse(BaseModel):
    id: str
    organization_id: str
    created_by_user_id: str | None = None
    updated_by_user_id: str | None = None
    recipe_key: str
    customer_key: str
    display_name: str
    status: CustomerDemoRecipeStatus
    latest_version_number: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None


class CustomerDemoRecipeVersionResponse(BaseModel):
    id: str
    recipe_record_id: str
    organization_id: str
    created_by_user_id: str | None = None
    version_number: int
    recipe: dict[str, Any]
    metadata: dict[str, Any] = Field(default_factory=dict)
    source: str | None = None
    change_summary: str | None = None
    created_at: str | None = None


class CustomerDemoRecipeDraftMutationResponse(BaseModel):
    draft: CustomerDemoRecipeDraftResponse
    version: CustomerDemoRecipeVersionResponse | None = None


class DaytonaRecipeLaunchOptions(BaseModel):
    organization_id: str
    backend_repo_url: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional backend repository URL. Defaults to DAYTONA_HOBBES_BACKEND_REPO "
            "or the Hobbes backend repo."
        ),
    )
    frontend_repo_url: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional frontend repository URL. Defaults to DAYTONA_HOBBES_FRONTEND_REPO "
            "or the Hobbes platform repo."
        ),
    )
    backend_branch: str | None = None
    frontend_branch: str | None = None
    snapshot_id: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional prepared Daytona snapshot ID/name. When provided, launch skips clone/install/"
            "migrate/seed and starts the Hobbes services from the snapshot."
        ),
    )
    base_snapshot_id: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional runtime Daytona snapshot ID/name. When provided, launch starts "
            "from the snapshot but still clones repositories and runs setup."
        ),
    )
    github_token: str | None = Field(
        None,
        min_length=1,
        description="Optional short-lived GitHub token for cloning private Hobbes repos.",
    )
    preview_expires_in_seconds: int = Field(3600, ge=60, le=24 * 60 * 60)
    public: bool = True
    create_timeout_seconds: int = Field(900, ge=10, le=1800)
    base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble"

    @field_validator(
        "backend_repo_url",
        "frontend_repo_url",
        "backend_branch",
        "frontend_branch",
        "snapshot_id",
        "base_snapshot_id",
        "github_token",
    )
    @classmethod
    def _strip_optional_recipe_launch_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class DaytonaRecipeLaunchRequest(DaytonaRecipeLaunchOptions):
    recipe: Literal["hobbes"] = "hobbes"


class DaytonaRecipePrepareOptions(BaseModel):
    organization_id: str
    backend_repo_url: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional backend repository URL. Defaults to DAYTONA_HOBBES_BACKEND_REPO "
            "or the Hobbes backend repo."
        ),
    )
    frontend_repo_url: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional frontend repository URL. Defaults to DAYTONA_HOBBES_FRONTEND_REPO "
            "or the Hobbes platform repo."
        ),
    )
    backend_branch: str | None = None
    frontend_branch: str | None = None
    snapshot_name: str | None = Field(
        None,
        min_length=1,
        description="Optional prepared Daytona snapshot name. Defaults to a generated Hobbes recipe name.",
    )
    base_snapshot_id: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional Daytona snapshot ID/name to use as the preparation sandbox base. "
            "The prepare flow still clones Hobbes, runs setup, and creates a fully prepared snapshot."
        ),
    )
    github_token: str | None = Field(
        None,
        min_length=1,
        description="Optional short-lived GitHub token for cloning private Hobbes repos.",
    )
    public: bool = True
    create_timeout_seconds: int = Field(900, ge=10, le=1800)
    snapshot_timeout_seconds: int = Field(1800, ge=60, le=4 * 60 * 60)
    base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble"
    delete_sandbox_after_snapshot: bool = True

    @field_validator(
        "backend_repo_url",
        "frontend_repo_url",
        "backend_branch",
        "frontend_branch",
        "snapshot_name",
        "github_token",
    )
    @classmethod
    def _strip_optional_recipe_prepare_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class DaytonaRecipePrepareRequest(DaytonaRecipePrepareOptions):
    recipe: Literal["hobbes"] = "hobbes"


class DaytonaRecipePhaseStatus(BaseModel):
    name: str
    status: str
    seconds: float | None = None
    logs: str | None = None


class DaytonaRecipeDiagnostics(BaseModel):
    logs_url: str
    cold_start_seconds: float = 0
    snapshot_start_seconds: float = 0
    launch_mode: Literal["prepare", "cold", "snapshot", "warm"] = "cold"
    sandbox_metadata: dict[str, Any] = Field(default_factory=dict)


class DaytonaRecipeLaunchResponse(BaseModel):
    sandbox_id: str
    preview_url: str
    phase_statuses: list[DaytonaRecipePhaseStatus] = Field(default_factory=list)
    demo_credentials: dict[str, str] = Field(default_factory=dict)
    demo_context: dict[str, Any] = Field(default_factory=dict)
    diagnostics: DaytonaRecipeDiagnostics


class DaytonaRecipePrepareResponse(BaseModel):
    snapshot_name: str
    sandbox_id: str
    phase_statuses: list[DaytonaRecipePhaseStatus] = Field(default_factory=list)
    demo_credentials: dict[str, str] = Field(default_factory=dict)
    demo_context: dict[str, Any] = Field(default_factory=dict)
    diagnostics: DaytonaRecipeDiagnostics


class DaytonaRecipePreflightCheck(BaseModel):
    name: str
    status: Literal["ready", "missing", "error", "skipped"]
    detail: str


class DaytonaRecipePreflightResponse(BaseModel):
    organization_id: str
    daytona_auth_configured: bool
    github_auth_configured: bool
    github_auth_source: Literal["env_token", "github_app", "missing"]
    snapshot_configured: bool
    ready_for_prepare: bool
    ready_for_cold_launch: bool
    ready_for_snapshot_launch: bool
    required_repositories: list[str] = Field(default_factory=list)
    checks: list[DaytonaRecipePreflightCheck] = Field(default_factory=list)


class HobbesGitHubAppStatusResponse(BaseModel):
    configured: bool
    app_slug: str | None = None
    install_url_configured: bool = False
    install_url: str | None = None
    state: str | None = None


class HobbesGitHubInstallUrlResponse(BaseModel):
    url: str
    state: str | None = None


class HobbesGitHubRepositoryResponse(BaseModel):
    id: str | None = None
    full_name: str | None = None
    name: str | None = None
    owner: str | None = None
    private: bool = False
    default_branch: str | None = None
    html_url: str | None = None
    clone_url: str | None = None
    updated_at: str | None = None


class HobbesGitHubRepositoriesResponse(BaseModel):
    installation_id: str
    total_count: int = 0
    repositories: list[HobbesGitHubRepositoryResponse] = Field(default_factory=list)


class HobbesGitHubInstallationUpsertRequest(BaseModel):
    organization_id: str
    installation_id: str | int
    account_login: str | None = None
    account_type: str | None = None
    account_id: str | int | None = None
    repository_selection: str | None = None
    permissions: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("account_login", "account_type", "repository_selection")
    @classmethod
    def _strip_optional_installation_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class HobbesGitHubInstallationSyncRequest(BaseModel):
    organization_id: str
    installation_id: str | int
    setup_action: str | None = None
    state: str | None = None

    @field_validator("setup_action", "state")
    @classmethod
    def _strip_optional_sync_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class HobbesGitHubInstallationResponse(BaseModel):
    id: str
    organization_id: str
    created_by_user_id: str | None = None
    installation_id: str
    account_login: str | None = None
    account_type: str | None = None
    account_id: str | None = None
    repository_selection: str | None = None
    permissions: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None


class HobbesGitHubDraftRecipeRequest(BaseModel):
    organization_id: str
    installation_id: str | int
    repo_full_name: str = Field(..., min_length=1)
    github_repository_id: str | int | None = None
    repo_url: str | None = None
    branch: str | None = None
    default_branch: str | None = None
    name: str | None = None
    root_dir: str | None = None
    demo: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("repo_full_name", "repo_url", "branch", "default_branch", "name", "root_dir")
    @classmethod
    def _strip_optional_draft_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class HobbesGitHubDraftRecipeResponse(BaseModel):
    recipe: HobbesRepoDemoRecipeResponse
    analysis: HobbesRepoAnalyzeResponse
    indexing_job: dict[str, Any] | None = None


class DaytonaAgentPolicyConfig(BaseModel):
    mode: Literal["read_only", "guided", "interactive"] = "read_only"
    allowed_actions: list[Literal["highlight", "point", "scroll", "click", "click_at", "type"]] = Field(
        default_factory=lambda: ["highlight", "scroll", "click"]
    )
    requires_confirmation: list[str] = Field(
        default_factory=lambda: ["type", "submit", "save", "send", "delete"]
    )
    blocked_intents: list[str] = Field(default_factory=list)
    blocked_text: list[str] = Field(default_factory=list)
    allowed_routes: list[str] = Field(default_factory=list)
    allow_submit: bool = False
    allow_sensitive: bool = False

    @field_validator("blocked_intents", "blocked_text", "allowed_routes", "requires_confirmation")
    @classmethod
    def _strip_policy_lists(cls, value: list[str]) -> list[str]:
        return [stripped for item in value if (stripped := item.strip())]


class DaytonaRemoteBrowserSessionRequest(BaseModel):
    organization_id: str
    url: str = Field(..., min_length=1)
    width: int = Field(1280, ge=320, le=2560)
    height: int = Field(900, ge=320, le=1800)
    device_scale_factor: float = Field(1.0, ge=1.0, le=3.0)

    @field_validator("url")
    @classmethod
    def _strip_url(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped.startswith(("http://", "https://")):
            raise ValueError("url must be an absolute HTTP(S) URL.")
        return stripped


class DaytonaRemoteBrowserSessionResponse(BaseModel):
    sandbox_id: str
    organization_id: str
    session_id: str
    url: str
    width: int
    height: int
    device_scale_factor: float = 1.0


class DaytonaRemoteBrowserScreenshotResponse(BaseModel):
    sandbox_id: str
    organization_id: str
    session_id: str
    url: str
    title: str = ""
    ready_state: str = ""
    scroll_x: int = 0
    scroll_y: int = 0
    width: int
    height: int
    mime_type: str
    data_url: str
    captured_at: float


class DaytonaRemoteBrowserObservationResponse(BaseModel):
    sandbox_id: str
    organization_id: str
    session_id: str
    url: str
    path: str = ""
    title: str = ""
    visible_text: str = ""
    ready_state: str = ""
    viewport: dict[str, Any] = Field(default_factory=dict)
    interactive_elements: list[dict[str, Any]] = Field(default_factory=list)
    page_context: dict[str, Any] = Field(default_factory=dict)
    screenshot: dict[str, Any] = Field(default_factory=dict)


class DaytonaRemoteBrowserWebRTCOfferRequest(BaseModel):
    organization_id: str
    sdp: str = Field(..., min_length=1)
    type: Literal["offer"] = "offer"
    fps: int = Field(15, ge=1, le=30)
    quality: int = Field(86, ge=1, le=100)
    source: Literal["auto", "screencast_jpeg", "capture_jpeg", "png"] = Field(
        "auto",
        description="Browser frame source for the WebRTC stream. PNG is cleanest but slower; screencast_jpeg is fastest.",
    )
    codec: Literal["auto", "h264", "vp8"] = Field(
        "auto",
        description="Preferred video codec for the WebRTC stream.",
    )
    max_bitrate_bps: int = Field(
        2_500_000,
        ge=250_000,
        le=12_000_000,
        description="Target encoder bitrate for the remote browser video stream.",
    )


class DaytonaRemoteBrowserWebRTCAnswerResponse(BaseModel):
    sandbox_id: str
    organization_id: str
    session_id: str
    sdp: str
    type: Literal["answer"] = "answer"


class DaytonaRemoteBrowserWebRTCIceServersResponse(BaseModel):
    sandbox_id: str
    organization_id: str
    session_id: str
    ice_servers: list[dict[str, Any]] = Field(default_factory=list)
    source: Literal["cloudflare", "env", "default"] = "default"
    ttl: int | None = None


class DaytonaRemoteBrowserVoiceSessionRequest(BaseModel):
    organization_id: str
    model: str = Field(
        "gpt-realtime-1.5",
        min_length=1,
        description="Realtime model used for speech-to-speech browser control.",
    )
    voice: str = Field(
        "marin",
        min_length=1,
        description="Realtime output voice.",
    )
    instructions: str | None = Field(
        None,
        description="Optional extra behavior instructions for the remote-browser voice agent.",
    )
    policy: DaytonaAgentPolicyConfig = Field(default_factory=DaytonaAgentPolicyConfig)

    @field_validator("model", "voice", "instructions")
    @classmethod
    def _strip_remote_voice_session_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class DaytonaRemoteBrowserVoiceSessionResponse(BaseModel):
    sandbox_id: str
    organization_id: str
    session_id: str
    realtime_url: str
    session: dict[str, Any]
    tools: list[dict[str, Any]] = Field(default_factory=list)
    client_secret: dict[str, Any]


class DaytonaRemoteBrowserInputRequest(BaseModel):
    organization_id: str
    type: Literal["click", "hover", "scroll", "key"]
    x: int = Field(0, ge=0, le=100000)
    y: int = Field(0, ge=0, le=100000)
    delta_y: int = Field(0, ge=-5000, le=5000)
    key: str | None = Field(None, max_length=64)
    text: str | None = Field(None, max_length=1000)

    @field_validator("key", "text")
    @classmethod
    def _strip_optional_input_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value or None


class DaytonaRemoteBrowserInputResponse(BaseModel):
    sandbox_id: str
    organization_id: str
    session_id: str
    result: dict[str, Any]


class DaytonaRemoteBrowserAgentRunRequest(BaseModel):
    organization_id: str
    user_request: str = Field(..., min_length=1)
    previous_steps: list[dict[str, Any]] = Field(default_factory=list, max_length=10)
    planner: Literal["deterministic", "model", "auto", "agentic", "visual"] = Field(
        "visual",
        description=(
            "Planner strategy for the remote browser. visual is screenshot-first and "
            "platform-agnostic; agentic uses DOM candidate tool calls."
        ),
    )
    mode: Literal["observe", "guide", "act"] = "act"
    max_steps: int = Field(1, ge=1, le=6)
    max_candidates: int = Field(12, ge=1, le=20)
    policy: DaytonaAgentPolicyConfig = Field(default_factory=DaytonaAgentPolicyConfig)

    @field_validator("user_request")
    @classmethod
    def _strip_remote_agent_request(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("user_request is required.")
        return stripped


class DaytonaRemoteBrowserAgentRunResponse(BaseModel):
    sandbox_id: str
    organization_id: str
    session_id: str
    status: Literal["running", "completed", "blocked"]
    executed_steps: list[dict[str, Any]] = Field(default_factory=list)
    next_step: dict[str, Any] | None = None
