"""
Evaluation dataset models for prompt experiments.
"""

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from .base import BaseModel


class EvalDataset(BaseModel):
    __tablename__ = "eval_datasets"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_eval_datasets_org_name"),
        Index(
            "uq_eval_datasets_org_langfuse_dataset_id",
            "organization_id",
            "langfuse_dataset_id",
            unique=True,
            postgresql_where=text("langfuse_dataset_id IS NOT NULL"),
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    prompt_name = Column(String(255), nullable=False)
    input_schema = Column(JSON, nullable=True)
    output_schema = Column(JSON, nullable=True)
    langfuse_dataset_id = Column(String(128), nullable=True)
    extra_metadata = Column("metadata", JSON, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    updated_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)


class EvalDatasetItem(BaseModel):
    __tablename__ = "eval_dataset_items"
    __table_args__ = (
        Index(
            "uq_eval_dataset_items_dataset_langfuse_item_id",
            "dataset_id",
            "langfuse_item_id",
            unique=True,
            postgresql_where=text("langfuse_item_id IS NOT NULL"),
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    dataset_id = Column(UUID(as_uuid=True), ForeignKey("eval_datasets.id", ondelete="CASCADE"), nullable=False, index=True)
    input_vars = Column(JSON, nullable=False)
    expected_output = Column(Text, nullable=True)
    langfuse_item_id = Column(String(128), nullable=True)
    extra_metadata = Column("metadata", JSON, nullable=True)
    order_index = Column(Integer, nullable=True)
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    updated_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)


class EvalSimulationBatch(BaseModel):
    __tablename__ = "eval_simulation_batches"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    prompt_name = Column(String(255), nullable=False)
    dataset_names = Column(JSON, nullable=True)
    status = Column(String(32), nullable=False, default="pending", index=True)
    aggregate_metrics = Column(JSON, nullable=True)
    # FK constraint exists at DB level (migration); no ORM model for prompt_optimization_runs
    optimization_run_id = Column(UUID(as_uuid=True), nullable=True)
    workflow_config = Column(JSON, nullable=True)  # Workflow orchestration request config
    # Full system prompt text in effect for this workflow run. Persisted here
    # (not in Step Functions state) to avoid the 256 KB SFN I/O payload limit.
    prompt_text = Column(Text, nullable=True)
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)


class CustomEvalSet(BaseModel):
    __tablename__ = "custom_eval_sets"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_custom_eval_sets_org_name"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    active_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey("custom_eval_set_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    updated_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)


class CustomEvalSetVersion(BaseModel):
    __tablename__ = "custom_eval_set_versions"
    __table_args__ = (
        UniqueConstraint("set_id", "version_number", name="uq_custom_eval_set_versions_set_version"),
        Index("idx_custom_eval_set_versions_set_status", "set_id", "status"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    set_id = Column(UUID(as_uuid=True), ForeignKey("custom_eval_sets.id", ondelete="CASCADE"), nullable=False, index=True)
    version_number = Column(Integer, nullable=False)
    status = Column(String(32), nullable=False, default="draft", index=True)
    model_name = Column(String(128), nullable=False, default="gemini-2.5-flash")
    temperature = Column(Float, nullable=False, default=0.0)
    notes = Column(Text, nullable=True)
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    archived_at = Column(DateTime(timezone=True), nullable=True)


class CustomEvalCriterion(BaseModel):
    __tablename__ = "custom_eval_criteria"
    __table_args__ = (
        UniqueConstraint("set_version_id", "key", name="uq_custom_eval_criteria_version_key"),
        Index("idx_custom_eval_criteria_version_order", "set_version_id", "order_index"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    set_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey("custom_eval_set_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    key = Column(String(128), nullable=False)
    name = Column(String(255), nullable=False)
    rubric = Column(Text, nullable=False)
    score_type = Column(String(32), nullable=False, default="continuous_0_1")
    pass_threshold = Column(Float, nullable=True)
    weight = Column(Float, nullable=False, default=1.0)
    order_index = Column(Integer, nullable=False, default=0)
    is_required = Column(Boolean, nullable=False, default=True)
    extra_metadata = Column("metadata", JSON, nullable=True)
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    updated_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)


class EvalRun(BaseModel):
    __tablename__ = "eval_runs"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    dataset_id = Column(UUID(as_uuid=True), ForeignKey("eval_datasets.id", ondelete="CASCADE"), nullable=False, index=True)
    batch_id = Column(UUID(as_uuid=True), ForeignKey("eval_simulation_batches.id", ondelete="SET NULL"), nullable=True, index=True)
    custom_eval_set_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey("custom_eval_set_versions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    prompt_name = Column(String(255), nullable=False)
    prompt_version = Column(String(64), nullable=True)
    langfuse_run_id = Column(String(128), nullable=True)
    status = Column(String(32), nullable=False, default="queued", index=True)
    config = Column(JSON, nullable=True)
    metrics = Column(JSON, nullable=True)
    extra_metadata = Column("metadata", JSON, nullable=True)
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)


class EvalRunItem(BaseModel):
    __tablename__ = "eval_run_items"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    run_id = Column(UUID(as_uuid=True), ForeignKey("eval_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    dataset_item_id = Column(UUID(as_uuid=True), ForeignKey("eval_dataset_items.id"), nullable=True, index=True)  # Nullable for LangFuse-only experiments
    input_vars = Column(JSON, nullable=False)
    output = Column(Text, nullable=True)
    scores = Column(JSON, nullable=True)
    status = Column(String(32), nullable=False, default="queued", index=True)
    trace_id = Column(String(128), nullable=True)
    langfuse_trace_id = Column(String(128), nullable=True)
    error_message = Column(Text, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)


class CustomEvalScoringSchedule(BaseModel):
    __tablename__ = "custom_eval_scoring_schedules"
    __table_args__ = (
        UniqueConstraint("organization_id", name="uq_scoring_schedules_org"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    is_enabled = Column(Boolean, nullable=False, default=True)
    cron_expressions = Column(JSON, nullable=True, default=list)
    active_eval_set_versions = Column(JSON, nullable=True, default=dict)
    first_run_at = Column(DateTime(timezone=True), nullable=True)
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    last_run_status = Column(String(32), nullable=True)
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    updated_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)


class CustomEvalScoringRun(BaseModel):
    __tablename__ = "custom_eval_scoring_runs"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    schedule_id = Column(UUID(as_uuid=True), ForeignKey("custom_eval_scoring_schedules.id", ondelete="SET NULL"), nullable=True, index=True)
    trigger_type = Column(String(32), nullable=False, default="on_demand")
    status = Column(String(32), nullable=False, default="pending", index=True)
    active_versions_used = Column(JSON, nullable=True, default=dict)
    select_criteria_keys = Column(JSON, nullable=True)
    trace_window_start = Column(DateTime(timezone=True), nullable=True)
    trace_window_end = Column(DateTime(timezone=True), nullable=True)
    traces_fetched = Column(Integer, nullable=False, default=0)
    traces_already_scored = Column(Integer, nullable=False, default=0)
    traces_scored = Column(Integer, nullable=False, default=0)
    traces_failed = Column(Integer, nullable=False, default=0)
    scores_posted = Column(Integer, nullable=False, default=0)
    error_message = Column(Text, nullable=True)
    extra_metadata = Column("metadata", JSON, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)


class CustomEvalTraceScore(BaseModel):
    __tablename__ = "custom_eval_trace_scores"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "trace_id",
            "criterion_key",
            "version_id",
            "data_source",
            name="uq_custom_eval_trace_scores_trace_criterion_version",
        ),
        Index(
            "idx_custom_eval_trace_scores_lookup",
            "organization_id",
            "data_source",
            "version_id",
            "criterion_key",
            "trace_created_at",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    trace_id = Column(String(128), nullable=False)
    score_name = Column(String(255), nullable=False)
    criterion_key = Column(String(128), nullable=False)
    criterion_name = Column(String(255), nullable=False)
    set_id = Column(UUID(as_uuid=True), ForeignKey("custom_eval_sets.id", ondelete="CASCADE"), nullable=False, index=True)
    version_id = Column(
        UUID(as_uuid=True),
        ForeignKey("custom_eval_set_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    data_source = Column(String(16), nullable=False, default="live", index=True)
    score_value = Column(Float, nullable=False)
    pass_threshold = Column(Float, nullable=True)
    reasoning = Column(Text, nullable=True)
    trace_created_at = Column(DateTime(timezone=True), nullable=False, index=True)
    source_run_id = Column(
        UUID(as_uuid=True),
        ForeignKey("custom_eval_scoring_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )


class CustomEvalScoreAggregate(BaseModel):
    __tablename__ = "custom_eval_score_aggregates"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "set_id",
            "version_id",
            "criterion_key",
            "data_source",
            "bucket_granularity",
            "bucket_start",
            name="uq_custom_eval_score_aggregates_bucket",
        ),
        Index(
            "idx_custom_eval_score_aggregates_lookup",
            "organization_id",
            "data_source",
            "version_id",
            "criterion_key",
            "bucket_granularity",
            "bucket_start",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    criterion_key = Column(String(128), nullable=False)
    criterion_name = Column(String(255), nullable=False)
    set_id = Column(UUID(as_uuid=True), ForeignKey("custom_eval_sets.id", ondelete="CASCADE"), nullable=False, index=True)
    version_id = Column(
        UUID(as_uuid=True),
        ForeignKey("custom_eval_set_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    data_source = Column(String(16), nullable=False, default="live", index=True)
    bucket_start = Column(DateTime(timezone=True), nullable=False, index=True)
    bucket_granularity = Column(String(16), nullable=False)
    avg_score = Column(Float, nullable=False)
    sample_count = Column(Integer, nullable=False, default=0)
    min_score = Column(Float, nullable=True)
    max_score = Column(Float, nullable=True)
    pass_rate = Column(Float, nullable=True)
    last_scored_at = Column(DateTime(timezone=True), nullable=True)


class BaselineTraceScore(BaseModel):
    __tablename__ = "baseline_trace_scores"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "trace_id",
            "evaluator_name",
            "data_source",
            name="uq_baseline_trace_scores_trace_evaluator_source",
        ),
        Index(
            "idx_baseline_trace_scores_lookup",
            "organization_id",
            "data_source",
            "evaluator_name",
            "trace_created_at",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    trace_id = Column(String(128), nullable=False)
    evaluator_name = Column(String(255), nullable=False)
    data_source = Column(String(16), nullable=False, default="live", index=True)
    score_value = Column(Float, nullable=False)
    reasoning = Column(Text, nullable=True)
    trace_created_at = Column(DateTime(timezone=True), nullable=False, index=True)
    score_created_at = Column(DateTime(timezone=True), nullable=True)


class BaselineScoreAggregate(BaseModel):
    __tablename__ = "baseline_score_aggregates"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "evaluator_name",
            "data_source",
            "bucket_granularity",
            "bucket_start",
            name="uq_baseline_score_aggregates_bucket",
        ),
        Index(
            "idx_baseline_score_aggregates_lookup",
            "organization_id",
            "data_source",
            "evaluator_name",
            "bucket_granularity",
            "bucket_start",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    evaluator_name = Column(String(255), nullable=False)
    data_source = Column(String(16), nullable=False, default="live", index=True)
    bucket_start = Column(DateTime(timezone=True), nullable=False, index=True)
    bucket_granularity = Column(String(16), nullable=False)
    avg_score = Column(Float, nullable=False)
    sample_count = Column(Integer, nullable=False, default=0)
    min_score = Column(Float, nullable=True)
    max_score = Column(Float, nullable=True)
    last_scored_at = Column(DateTime(timezone=True), nullable=True)
