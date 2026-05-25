"""
Knowledge Gap Analysis models.

Stores CDC schedules, pipeline run logs, raw findings from gap analysis,
consolidated user-facing summaries, and cached LLM validation results for
asset-attached gap resolutions.
"""

from sqlalchemy import (
    Boolean,
    CheckConstraint,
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
from sqlalchemy.dialects.postgresql import ENUM as PgEnum, JSONB, UUID
from sqlalchemy.sql import func

from .base import BaseModel


class KnowledgeGapAnalysisSchedule(BaseModel):
    """CDC watermark and enablement flag per organization."""

    __tablename__ = "knowledge_gap_analysis_schedules"
    __table_args__ = (
        UniqueConstraint("organization_id", name="uq_kg_schedules_org"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    is_enabled = Column(Boolean, nullable=False, default=True)
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    last_run_status = Column(String(32), nullable=True)
    first_run_at = Column(DateTime(timezone=True), nullable=True)
    created_by_user_id = Column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=True
    )
    # Autonomous scheduling fields
    auto_run_enabled = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    auto_run_cadence_hours = Column(Integer, nullable=False, default=24, server_default=text("24"))
    auto_run_config = Column(JSON, nullable=True)  # smart trace selection overrides


class OptimizationPipelineSchedule(BaseModel):
    """Autonomous scheduling configuration for prompt optimization per organization."""

    __tablename__ = "optimization_pipeline_schedules"
    __table_args__ = (
        UniqueConstraint("organization_id", name="uq_opt_schedules_org"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    is_enabled = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    auto_run_enabled = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    auto_run_cadence_hours = Column(Integer, nullable=False, default=168, server_default=text("168"))  # 7 days
    auto_run_config = Column(JSON, nullable=True)  # smart trace selection overrides
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    last_run_status = Column(String(32), nullable=True)
    first_run_at = Column(DateTime(timezone=True), nullable=True)
    created_by_user_id = Column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=True
    )
    updated_by_user_id = Column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=True
    )


class KnowledgeGapAnalysisRun(BaseModel):
    """One row per pipeline execution."""

    __tablename__ = "knowledge_gap_analysis_runs"
    __table_args__ = (
        Index(
            "idx_kg_runs_org_status_created",
            "organization_id",
            "status",
            "created_at",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    schedule_id = Column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_gap_analysis_schedules.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    trigger_type = Column(String(32), nullable=False, default="on_demand")
    status = Column(String(32), nullable=False, default="pending", index=True)
    # Source attribution: "real_session" (default — actual customer traffic) or
    # "simulated" (eval simulation batch / persona run). Set at run creation;
    # propagates to summaries during consolidation.
    source_type = Column(
        String(32),
        nullable=False,
        default="real_session",
        server_default=text("'real_session'"),
    )
    # Only set when source_type == "simulated". Links the run back to the
    # EvalSimulationBatch that triggered it. ON DELETE SET NULL at the DB level
    # so deleting an old batch does not cascade-delete its gap analysis history.
    source_batch_id = Column(
        UUID(as_uuid=True),
        ForeignKey("eval_simulation_batches.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    trace_window_start = Column(DateTime(timezone=True), nullable=True)
    trace_window_end = Column(DateTime(timezone=True), nullable=True)
    traces_fetched = Column(Integer, nullable=False, default=0)
    traces_flagged = Column(Integer, nullable=False, default=0)
    traces_analyzed = Column(Integer, nullable=False, default=0)
    findings_created = Column(Integer, nullable=False, default=0)
    consolidation_status = Column(String(32), nullable=True)
    summaries_created = Column(Integer, nullable=False, default=0)
    error_message = Column(Text, nullable=True)
    extra_metadata = Column("metadata", JSON, nullable=True)
    processed_trace_ids = Column(JSON, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    last_trace_created_at = Column(DateTime(timezone=True), nullable=True)


class KnowledgeGapRawFinding(BaseModel):
    """Append-only log of individual gap findings from Agent 2."""

    __tablename__ = "knowledge_gap_raw_findings"
    __table_args__ = (
        Index(
            "idx_kg_raw_findings_org_consolidated",
            "organization_id",
            "is_consolidated",
        ),
        Index(
            "idx_kg_raw_findings_org_trace",
            "organization_id",
            "trace_id",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    run_id = Column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_gap_analysis_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    trace_id = Column(String(256), nullable=False)
    trace_created_at = Column(DateTime(timezone=True), nullable=True)
    finding_data = Column(JSON, nullable=False)
    is_consolidated = Column(Boolean, nullable=False, default=False)


class KnowledgeGapSummary(BaseModel):
    """User-facing consolidated knowledge gap summaries."""

    __tablename__ = "knowledge_gap_summaries"
    __table_args__ = (
        Index("idx_kg_summaries_org_status", "organization_id", "status"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    run_id = Column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_gap_analysis_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    topic = Column(String(255), nullable=False)
    category = Column(String(32), nullable=False)
    summary = Column(Text, nullable=False)
    occurrence_count = Column(Integer, nullable=False, default=1)
    raw_finding_ids = Column(JSON, nullable=True)
    suggested_action = Column(Text, nullable=True)
    status = Column(String(32), nullable=False, default="active")
    # Source attribution. Mirrors the run's source_type; used to keep real and
    # simulated summaries in separate consolidation buckets and to filter the
    # knowledge gaps UI. source_batch_id is intentionally NOT carried on
    # summaries because consolidation aggregates findings across batches.
    source_type = Column(
        String(32),
        nullable=False,
        default="real_session",
        server_default=text("'real_session'"),
    )
    first_seen_at = Column(DateTime(timezone=True), nullable=True)
    last_seen_at = Column(DateTime(timezone=True), nullable=True)
    dismissed_at = Column(DateTime(timezone=True), nullable=True)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    # Classification of where this gap's fix lives — consumed by the
    # KG-driven prompt-update flow. Nullable for backfill compatibility.
    resolution_type = Column(
        PgEnum(
            "prompt_update",
            "other",
            "config_change",
            "product_capture",
            name="knowledge_gap_resolution_type",
            create_type=False,
        ),
        nullable=True,
    )
    resolution_type_confidence = Column(Float, nullable=True)
    # Prompt-update-resolution attribution FKs. All nullable so existing and
    # manually-resolved rows stay valid. ON DELETE SET NULL on all three so
    # historical rows survive cleanup rather than cascading.
    resolved_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    resolved_by_prompt_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey("prompt_version_metadata.id", ondelete="SET NULL"),
        nullable=True,
    )
    resolved_by_optimization_batch_id = Column(
        UUID(as_uuid=True),
        ForeignKey("eval_simulation_batches.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Asset-attached resolution attribution. Populated when a gap is resolved
    # by attaching a knowledge source rather than via prompt update. Both are
    # nullable so prompt-update / manual / dismissed rows stay valid. ON
    # DELETE SET NULL mirrors the other resolved_by_* columns so historical
    # resolved rows survive asset deletion rather than cascading.
    resolved_by_organization_video_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organization_videos.id", ondelete="SET NULL"),
        nullable=True,
    )
    resolved_by_presentation_deck_id = Column(
        UUID(as_uuid=True),
        ForeignKey("presentation_decks.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Training-session resolution attribution. Populated when an
    # `unanswered_question` gap is resolved by an authenticated user
    # answering it through the in-platform training modal. Nullable, ON
    # DELETE SET NULL mirrors the other resolved_by_* columns so historical
    # resolved rows survive session cleanup rather than cascading.
    resolved_by_training_session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_interviewer_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Auto-regen-produced prompt version for training-resolved gaps. Lets the
    # resolved-banner render a prior→after diff modal the same way as
    # prompt-update-resolved gaps. Sibling to (not overloaded with)
    # ``resolved_by_prompt_version_id`` so the two resolution paths stay
    # distinguishable in the UX. ON DELETE SET NULL preserves historical rows.
    auto_regen_prompt_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey("prompt_version_metadata.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Outcome of the most recent prompt-update attempt for this gap. Populated
    # by terminal-reconciliation on workflow_complete_no_changes / failed, and
    # cleared on a new attempt start or a successful resolution. Shape:
    #   {status: "no_changes" | "failed", batch_id: uuid,
    #    failed_at: iso-8601, error?: str}
    last_prompt_update_outcome = Column(JSONB, nullable=True)


class KnowledgeGapAssetValidation(BaseModel):
    """Cached LLM validation result for a (knowledge gap, asset) pair.

    Populated when a user runs validation against a candidate asset in the
    "Attach knowledge source" flow. Cache invalidation is by JSONB equality on
    ``asset_version_snapshot`` — when the snapshot computed from the asset's
    current state matches the stored one the cache hits, otherwise the LLM
    is re-invoked. Only successful Claude responses are persisted; transient
    failures (timeout, parse error) never write a row.
    """

    __tablename__ = "knowledge_gap_asset_validations"
    __table_args__ = (
        CheckConstraint(
            "asset_type IN ('video', 'presentation_deck')",
            name="ck_kgav_asset_type",
        ),
        CheckConstraint(
            "verdict IN ('addresses', 'partial', 'not_relevant')",
            name="ck_kgav_verdict",
        ),
        CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="ck_kgav_confidence_range",
        ),
        CheckConstraint(
            "(asset_type = 'video'"
            " AND organization_video_id IS NOT NULL"
            " AND presentation_deck_id IS NULL)"
            " OR (asset_type = 'presentation_deck'"
            " AND presentation_deck_id IS NOT NULL"
            " AND organization_video_id IS NULL)",
            name="exactly_one_asset_fk",
        ),
        Index("idx_kgav_org_id", "organization_id"),
        Index("idx_kgav_summary_id", "summary_id"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    summary_id = Column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_gap_summaries.id", ondelete="CASCADE"),
        nullable=False,
    )
    asset_type = Column(String(32), nullable=False)
    organization_video_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organization_videos.id", ondelete="CASCADE"),
        nullable=True,
    )
    presentation_deck_id = Column(
        UUID(as_uuid=True),
        ForeignKey("presentation_decks.id", ondelete="CASCADE"),
        nullable=True,
    )
    verdict = Column(String(32), nullable=False)
    confidence = Column(Float, nullable=False)
    snippets = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    rationale = Column(Text, nullable=False, server_default=text("''"))
    asset_version_snapshot = Column(JSONB, nullable=False)
    validated_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    validated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
