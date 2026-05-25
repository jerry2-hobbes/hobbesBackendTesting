"""
Tests for review fixes:
- Shared concurrency guard utility (concurrency_utils.py)
- Security: _check_org_access rejects None users (both routers)
- Concurrency: trigger_consolidation now uses concurrency guard
- Transaction integrity: stale batch cleanup committed before 409
- API key empty string validation
- DB model index declarations
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from evals.concurrency_utils import ConcurrencyConflictError, check_and_clean_in_flight


# ═══════════════════════════════════════════════════════════════════════════
# 1. concurrency_utils.check_and_clean_in_flight
# ═══════════════════════════════════════════════════════════════════════════


class TestCheckAndCleanInFlight:
    """Unit tests for the shared concurrency guard helper."""

    @pytest.mark.asyncio
    async def test_empty_in_flight_is_noop(self):
        session = AsyncMock()
        await check_and_clean_in_flight(
            in_flight=[],
            stale_cutoff=datetime.now(timezone.utc),
            get_reference_time=lambda r: r.started_at,
            mark_stale=lambda r: None,
            build_conflict_message=lambda r: "conflict",
            session=session,
        )
        session.flush.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fresh_row_raises_conflict(self):
        now = datetime.now(timezone.utc)
        stale_cutoff = now - timedelta(minutes=30)
        fresh_row = SimpleNamespace(id="row-1", started_at=now - timedelta(minutes=5))

        session = AsyncMock()
        with pytest.raises(ConcurrencyConflictError, match="conflict for row-1"):
            await check_and_clean_in_flight(
                in_flight=[fresh_row],
                stale_cutoff=stale_cutoff,
                get_reference_time=lambda r: r.started_at,
                mark_stale=lambda r: None,
                build_conflict_message=lambda r: f"conflict for {r.id}",
                session=session,
            )
        session.flush.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_stale_row_is_marked_and_flushed(self):
        now = datetime.now(timezone.utc)
        stale_cutoff = now - timedelta(minutes=30)
        stale_row = SimpleNamespace(
            id="row-1",
            started_at=now - timedelta(minutes=60),
            status="running",
        )

        marked = []
        session = AsyncMock()

        await check_and_clean_in_flight(
            in_flight=[stale_row],
            stale_cutoff=stale_cutoff,
            get_reference_time=lambda r: r.started_at,
            mark_stale=lambda r: marked.append(r.id),
            build_conflict_message=lambda r: "conflict",
            session=session,
        )
        assert marked == ["row-1"]
        session.flush.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_excluded_row_is_skipped(self):
        now = datetime.now(timezone.utc)
        stale_cutoff = now - timedelta(minutes=30)
        fresh_row = SimpleNamespace(id="row-1", started_at=now - timedelta(minutes=5))

        session = AsyncMock()
        # Should NOT raise because the fresh row is excluded
        await check_and_clean_in_flight(
            in_flight=[fresh_row],
            stale_cutoff=stale_cutoff,
            get_reference_time=lambda r: r.started_at,
            mark_stale=lambda r: None,
            build_conflict_message=lambda r: "conflict",
            session=session,
            exclude_id="row-1",
        )
        session.flush.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_mixed_stale_and_fresh_raises_after_marking_stale(self):
        now = datetime.now(timezone.utc)
        stale_cutoff = now - timedelta(minutes=30)
        stale_row = SimpleNamespace(
            id="stale-1", started_at=now - timedelta(minutes=60)
        )
        fresh_row = SimpleNamespace(
            id="fresh-1", started_at=now - timedelta(minutes=5)
        )

        marked = []
        session = AsyncMock()
        with pytest.raises(ConcurrencyConflictError):
            await check_and_clean_in_flight(
                in_flight=[stale_row, fresh_row],
                stale_cutoff=stale_cutoff,
                get_reference_time=lambda r: r.started_at,
                mark_stale=lambda r: marked.append(r.id),
                build_conflict_message=lambda r: f"conflict {r.id}",
                session=session,
            )
        assert "stale-1" in marked
        session.flush.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_naive_timezone_is_handled(self):
        """Rows with naive (tz-unaware) timestamps are treated as UTC."""
        now = datetime.now(timezone.utc)
        stale_cutoff = now - timedelta(minutes=30)
        # Naive timestamp (no tzinfo) — should be treated as UTC
        naive_row = SimpleNamespace(
            id="row-1",
            started_at=datetime.utcnow() - timedelta(minutes=60),
        )

        marked = []
        session = AsyncMock()
        await check_and_clean_in_flight(
            in_flight=[naive_row],
            stale_cutoff=stale_cutoff,
            get_reference_time=lambda r: r.started_at,
            mark_stale=lambda r: marked.append(r.id),
            build_conflict_message=lambda r: "conflict",
            session=session,
        )
        assert marked == ["row-1"]

    @pytest.mark.asyncio
    async def test_none_reference_time_treated_as_stale(self):
        """Row with no reference time at all should be treated as stale (not fresh)."""
        now = datetime.now(timezone.utc)
        stale_cutoff = now - timedelta(minutes=30)
        row = SimpleNamespace(id="row-1", started_at=None)

        marked = []
        session = AsyncMock()
        await check_and_clean_in_flight(
            in_flight=[row],
            stale_cutoff=stale_cutoff,
            get_reference_time=lambda r: r.started_at,
            mark_stale=lambda r: marked.append(r.id),
            build_conflict_message=lambda r: "conflict",
            session=session,
        )
        # None ref time means is_fresh=False → treated as stale
        assert marked == ["row-1"]


# ═══════════════════════════════════════════════════════════════════════════
# 2. Security: _check_org_access rejects None user
# ═══════════════════════════════════════════════════════════════════════════


class TestCheckOrgAccessSecurity:
    """Both routers must raise 403 when org access cannot be verified."""

    def test_knowledge_gap_router_rejects_none_user_in_production(self, monkeypatch):
        monkeypatch.delenv("EVALS_ALLOW_UNAUTH", raising=False)
        from fastapi import HTTPException
        from evals.knowledge_gap_router import _check_org_access

        with pytest.raises(HTTPException) as exc_info:
            _check_org_access(None, "org-123")
        assert exc_info.value.status_code == 403

    def test_knowledge_gap_router_rejects_none_user_when_unauth_enabled(self, monkeypatch):
        monkeypatch.setenv("EVALS_ALLOW_UNAUTH", "true")
        from fastapi import HTTPException
        from evals.knowledge_gap_router import _check_org_access

        with pytest.raises(HTTPException) as exc_info:
            _check_org_access(None, "org-123")
        assert exc_info.value.status_code == 403

    def test_knowledge_gap_router_accepts_valid_user(self):
        from evals.knowledge_gap_router import _check_org_access

        user = SimpleNamespace(
            id="user-1",
            organization_id="org-123",
            organizations=["org-123"],
        )
        with patch("evals.knowledge_gap_router.ensure_user_org_access") as mock:
            _check_org_access(user, "org-123")
            mock.assert_called_once_with(user, "org-123")

    def test_optimization_router_rejects_none_user_in_production(self, monkeypatch):
        monkeypatch.delenv("EVALS_ALLOW_UNAUTH", raising=False)
        from fastapi import HTTPException
        from evals.optimization_workflow_router import _check_org_access

        with pytest.raises(HTTPException) as exc_info:
            _check_org_access(None, "org-456")
        assert exc_info.value.status_code == 403

    def test_optimization_router_rejects_none_user_when_unauth_enabled(self, monkeypatch):
        monkeypatch.setenv("EVALS_ALLOW_UNAUTH", "true")
        from fastapi import HTTPException
        from evals.optimization_workflow_router import _check_org_access

        with pytest.raises(HTTPException) as exc_info:
            _check_org_access(None, "org-456")
        assert exc_info.value.status_code == 403

    def test_optimization_router_accepts_valid_user(self):
        from evals.optimization_workflow_router import _check_org_access

        user = SimpleNamespace(
            id="user-1",
            organization_id="org-456",
            organizations=["org-456"],
        )
        with patch("auth.dependencies.ensure_user_org_access") as mock:
            _check_org_access(user, "org-456")
            mock.assert_called_once_with(user, "org-456")


# ═══════════════════════════════════════════════════════════════════════════
# 3. API key empty string validation
# ═══════════════════════════════════════════════════════════════════════════


class TestApiKeyValidation:

    def test_empty_string_api_key_raises(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "  ")

        from evals.knowledge_gap_service import KnowledgeGapService

        service = KnowledgeGapService.__new__(KnowledgeGapService)
        service._anthropic_client = None

        with pytest.raises(ValueError, match="not configured"):
            service._get_anthropic_client()

    def test_valid_api_key_creates_client(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-123")

        from evals.knowledge_gap_service import KnowledgeGapService

        service = KnowledgeGapService.__new__(KnowledgeGapService)
        service._anthropic_client = None

        with patch("evals.knowledge_gap_service.AsyncAnthropic") as MockClient:
            client = service._get_anthropic_client()
            MockClient.assert_called_once_with(api_key="test-key-123")

    def test_both_keys_unset_raises(self, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

        from evals.knowledge_gap_service import KnowledgeGapService

        service = KnowledgeGapService.__new__(KnowledgeGapService)
        service._anthropic_client = None

        with pytest.raises(ValueError, match="not configured"):
            service._get_anthropic_client()


class TestKnowledgeGapModelDefaults:

    def test_defaults_use_requested_claude_models(self):
        from evals import knowledge_gap_service as kg

        assert kg._FLAGGING_MODEL == "claude-sonnet-4-6"
        assert kg._ANALYSIS_MODEL == "claude-opus-4-6"
        assert kg._CONSOLIDATION_MODEL == "claude-opus-4-6"


class TestKnowledgeGapLocking:

    @pytest.mark.asyncio
    async def test_run_creation_lock_uses_shared_namespace(self):
        """Helper must take the source-typed lock so trigger_analysis,
        trigger_consolidation, the scheduled cron, and the SFN guard all
        serialise on the same key per source bucket. Defaults to
        real_session for the legacy callsite (consolidation)."""
        from evals.knowledge_gap_router import _acquire_knowledge_gap_run_lock

        session = AsyncMock()
        with patch("evals.knowledge_gap_router.acquire_org_advisory_lock", new=AsyncMock()) as mock_lock:
            await _acquire_knowledge_gap_run_lock(session, "org-123")

        mock_lock.assert_awaited_once_with(session, "kg_pipeline_real_session", "org-123")

    @pytest.mark.asyncio
    async def test_run_creation_lock_namespaces_by_source_type(self):
        """Explicit source_type must change the lock key so real-session and
        simulated runs serialise in independent buckets."""
        from evals.knowledge_gap_router import _acquire_knowledge_gap_run_lock

        session = AsyncMock()
        with patch("evals.knowledge_gap_router.acquire_org_advisory_lock", new=AsyncMock()) as mock_lock:
            await _acquire_knowledge_gap_run_lock(session, "org-123", source_type="simulated")

        mock_lock.assert_awaited_once_with(session, "kg_pipeline_simulated", "org-123")


# ═══════════════════════════════════════════════════════════════════════════
# 4. DB model index declarations
# ═══════════════════════════════════════════════════════════════════════════


class TestDBModelIndexes:

    def test_runs_table_has_composite_index(self):
        from db.models.knowledge_gap import KnowledgeGapAnalysisRun

        index_names = {idx.name for idx in KnowledgeGapAnalysisRun.__table__.indexes}
        assert "idx_kg_runs_org_status_created" in index_names

    def test_raw_findings_has_org_trace_index(self):
        from db.models.knowledge_gap import KnowledgeGapRawFinding

        index_names = {idx.name for idx in KnowledgeGapRawFinding.__table__.indexes}
        assert "idx_kg_raw_findings_org_trace" in index_names
        assert "idx_kg_raw_findings_org_consolidated" in index_names

    def test_trace_id_column_width(self):
        from db.models.knowledge_gap import KnowledgeGapRawFinding

        col = KnowledgeGapRawFinding.__table__.c.trace_id
        assert col.type.length == 256


# ═══════════════════════════════════════════════════════════════════════════
# 5. Batch scoring service still uses shared concurrency guard correctly
# ═══════════════════════════════════════════════════════════════════════════


class TestBatchScoringConcurrencyIntegration:
    """Verify BatchScoringService._concurrency_guard delegates to shared utility."""

    @pytest.mark.asyncio
    async def test_concurrency_guard_raises_on_fresh_run(self):
        from evals.batch_scoring_service import BatchScoringService

        now = datetime.now(timezone.utc)
        fresh_run = SimpleNamespace(
            id="run-1",
            organization_id="org-1",
            status="running",
            started_at=now - timedelta(minutes=5),
            created_at=now - timedelta(minutes=5),
            error_message=None,
            completed_at=None,
        )

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [fresh_run]
        mock_session.execute = AsyncMock(return_value=mock_result)

        service = BatchScoringService(mock_session)
        with pytest.raises(ConcurrencyConflictError, match="already in progress"):
            await service._concurrency_guard(
                organization_id="org-1",
                now=now,
            )

    @pytest.mark.asyncio
    async def test_concurrency_guard_marks_stale_run_failed(self):
        from evals.batch_scoring_service import BatchScoringService

        now = datetime.now(timezone.utc)
        stale_run = SimpleNamespace(
            id="run-1",
            organization_id="org-1",
            status="running",
            started_at=now - timedelta(minutes=60),
            created_at=now - timedelta(minutes=60),
            error_message=None,
            completed_at=None,
        )

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [stale_run]
        mock_session.execute = AsyncMock(return_value=mock_result)

        service = BatchScoringService(mock_session)
        await service._concurrency_guard(
            organization_id="org-1",
            now=now,
        )
        assert stale_run.status == "failed"
        assert stale_run.completed_at == now
        mock_session.flush.assert_awaited_once()


# ═══════════════════════════════════════════════════════════════════════════
# 6. Optimization workflow service concurrency guard integration
# ═══════════════════════════════════════════════════════════════════════════


class TestOptimizationWorkflowConcurrency:

    @pytest.mark.asyncio
    async def test_raises_on_fresh_batch(self):
        from evals.optimization_workflow_service import _concurrency_guard

        now = datetime.now(timezone.utc)
        fresh_batch = SimpleNamespace(
            id="batch-1",
            status="optimizing",
            updated_at=now - timedelta(minutes=5),
            created_at=now - timedelta(minutes=10),
            aggregate_metrics={},
        )

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [fresh_batch]
        mock_session.execute = AsyncMock(return_value=mock_result)

        with pytest.raises(ConcurrencyConflictError, match="already in progress"):
            await _concurrency_guard(
                mock_session,
                organization_id="org-1",
                now=now,
            )

    @pytest.mark.asyncio
    async def test_marks_stale_batch_failed(self):
        from evals.optimization_workflow_service import _concurrency_guard

        now = datetime.now(timezone.utc)
        stale_batch = SimpleNamespace(
            id="batch-1",
            status="optimizing",
            updated_at=now - timedelta(minutes=120),
            created_at=now - timedelta(minutes=120),
            aggregate_metrics={},
        )

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [stale_batch]
        mock_session.execute = AsyncMock(return_value=mock_result)

        await _concurrency_guard(
            mock_session,
            organization_id="org-1",
            now=now,
        )
        assert stale_batch.status == "failed"
        assert "Stale" in stale_batch.aggregate_metrics.get("workflow_error", "")

    @pytest.mark.asyncio
    async def test_excludes_own_batch(self):
        from evals.optimization_workflow_service import _concurrency_guard

        now = datetime.now(timezone.utc)
        own_batch = SimpleNamespace(
            id="batch-self",
            status="running",
            updated_at=now - timedelta(minutes=1),
            created_at=now - timedelta(minutes=5),
            aggregate_metrics={},
        )

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [own_batch]
        mock_session.execute = AsyncMock(return_value=mock_result)

        # Should NOT raise because the batch is excluded
        await _concurrency_guard(
            mock_session,
            organization_id="org-1",
            now=now,
            exclude_batch_id="batch-self",
        )


# ═══════════════════════════════════════════════════════════════════════════
# 7. Knowledge gap service concurrency guard integration
# ═══════════════════════════════════════════════════════════════════════════


class TestKnowledgeGapConcurrency:

    @pytest.mark.asyncio
    async def test_raises_on_fresh_run(self):
        from evals.knowledge_gap_service import KnowledgeGapService

        now = datetime.now(timezone.utc)
        fresh_run = SimpleNamespace(
            id="run-1",
            started_at=now - timedelta(minutes=5),
            status="running",
            error_message=None,
            completed_at=None,
        )

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [fresh_run]
        mock_session.execute = AsyncMock(return_value=mock_result)

        service = KnowledgeGapService.__new__(KnowledgeGapService)
        service.session = mock_session

        with pytest.raises(RuntimeError, match="already in progress"):
            await service._concurrency_guard("org-1", now)

    @pytest.mark.asyncio
    async def test_marks_stale_run_failed(self):
        from evals.knowledge_gap_service import KnowledgeGapService

        now = datetime.now(timezone.utc)
        stale_run = SimpleNamespace(
            id="run-1",
            started_at=now - timedelta(minutes=60),
            status="running",
            error_message=None,
            completed_at=None,
        )

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [stale_run]
        mock_session.execute = AsyncMock(return_value=mock_result)

        service = KnowledgeGapService.__new__(KnowledgeGapService)
        service.session = mock_session

        await service._concurrency_guard("org-1", now)
        assert stale_run.status == "failed"
        assert stale_run.completed_at == now


# ═══════════════════════════════════════════════════════════════════════════
# 8. ConcurrencyConflictError re-export from batch_scoring_service
# ═══════════════════════════════════════════════════════════════════════════


class TestConcurrencyConflictErrorExports:

    def test_importable_from_concurrency_utils(self):
        from evals.concurrency_utils import ConcurrencyConflictError as CCE1
        assert issubclass(CCE1, Exception)

    def test_importable_from_batch_scoring_service(self):
        from evals.batch_scoring_service import ConcurrencyConflictError as CCE2
        assert issubclass(CCE2, Exception)

    def test_importable_from_optimization_workflow_service(self):
        from evals.optimization_workflow_service import ConcurrencyConflictError as CCE3
        assert issubclass(CCE3, Exception)

    def test_all_are_same_class(self):
        from evals.concurrency_utils import ConcurrencyConflictError as CCE1
        from evals.batch_scoring_service import ConcurrencyConflictError as CCE2
        from evals.optimization_workflow_service import ConcurrencyConflictError as CCE3
        assert CCE1 is CCE2
        assert CCE1 is CCE3
