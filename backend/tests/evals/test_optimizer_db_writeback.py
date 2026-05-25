"""Tests for prompt optimizer DB writeback under the block-based prompt model."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from prompt_optimizer.services.prompt_to_db_extractor import (
    build_impacted_db_fields,
    extract_db_field_updates,
)


class _DumpableNamespace(SimpleNamespace):
    """SimpleNamespace with a ``model_dump`` method for Pydantic compat."""

    def model_dump(self, **kwargs):
        return vars(self)


def _make_mock_session(**kwargs):
    """Build a mock session with ``begin_nested`` async context manager."""

    @asynccontextmanager
    async def _begin_nested():
        yield

    return SimpleNamespace(
        commit=AsyncMock(),
        close=AsyncMock(),
        flush=AsyncMock(),
        begin_nested=_begin_nested,
        **kwargs,
    )


def _patch_persist_session(monkeypatch, batch):
    """Patch the fresh-session machinery used after the A/B test."""
    persist_session = SimpleNamespace(
        commit=AsyncMock(),
        close=AsyncMock(),
    )
    monkeypatch.setattr(
        "evals.workflow_steps.base.get_db_session",
        AsyncMock(return_value=persist_session),
    )
    monkeypatch.setattr(
        "evals.workflow_steps.base.load_batch",
        AsyncMock(return_value=batch),
    )
    return persist_session


_ORIGINAL_PROMPT = """\
# HOBBES PROPRIETARY SECTION

## VOICE INTERACTION MECHANICS
Voice rules content (locked).

# COMPANY CONTEXT AND COACHING SECTION

## DISCOVERY FRAMEWORK
Original discovery flow content.

## PRICING, BOOKING & INTEGRATIONS
Original booking instructions.

# TOOLS AND ACTION POLICY

## TOOL CONTRACT
Global tool contract.

## ORGANIZATION TOOL PREFERENCES
Original org tool preferences.
"""

_UPDATED_PROMPT = """\
# HOBBES PROPRIETARY SECTION

## VOICE INTERACTION MECHANICS
Voice rules content (locked).

# COMPANY CONTEXT AND COACHING SECTION

## DISCOVERY FRAMEWORK
Updated discovery flow content with better discovery questions.

## PRICING, BOOKING & INTEGRATIONS
Updated booking instructions with clearer CTA.

# TOOLS AND ACTION POLICY

## TOOL CONTRACT
Global tool contract.

## ORGANIZATION TOOL PREFERENCES
Updated org tool preferences that prefer slides for pricing.
"""


class TestExtractDbFieldUpdates:
    def test_extracts_modified_company_block(self):
        updates = extract_db_field_updates(
            updated_prompt=_UPDATED_PROMPT,
            original_prompt=_ORIGINAL_PROMPT,
        )

        assert "company_prompt_body" in updates
        assert "discovery questions" in updates["company_prompt_body"]
        assert "clearer CTA" in updates["company_prompt_body"]

    def test_extracts_modified_tool_preferences_only(self):
        updates = extract_db_field_updates(
            updated_prompt=_UPDATED_PROMPT,
            original_prompt=_ORIGINAL_PROMPT,
        )

        assert updates["tools_policy_prompt"] == (
            "Updated org tool preferences that prefer slides for pricing."
        )

    def test_skips_locked_block(self):
        updated = _UPDATED_PROMPT.replace(
            "Voice rules content (locked).",
            "Updated voice rules content (still locked).",
        )
        updates = extract_db_field_updates(
            updated_prompt=updated,
            original_prompt=_UPDATED_PROMPT,
        )

        assert "company_prompt_body" not in updates
        assert "tools_policy_prompt" not in updates

    def test_restrict_to_fields_limits_output(self):
        updates = extract_db_field_updates(
            updated_prompt=_UPDATED_PROMPT,
            original_prompt=_ORIGINAL_PROMPT,
            restrict_to_fields={"company_prompt_body"},
        )

        assert "company_prompt_body" in updates
        assert "tools_policy_prompt" not in updates


class TestBuildImpactedDbFields:
    def test_maps_company_and_hybrid_section_changes(self):
        proposed = [
            {"change_id": "c1", "section_name": "COMPANY_CONTEXT_AND_COACHING_SECTION"},
            {"change_id": "c2", "section_name": "ORGANIZATION_TOOL_PREFERENCES"},
        ]

        result = build_impacted_db_fields(proposed)

        assert result["c1"] == "company_prompt_body"
        assert result["c2"] == "tools_policy_prompt"

    def test_skips_locked_sections(self):
        proposed = [
            {"change_id": "c1", "section_name": "HOBBES_PROPRIETARY_SECTION"},
            {"change_id": "c2", "section_name": "VOICE_INTERACTION_MECHANICS"},
        ]

        result = build_impacted_db_fields(proposed)

        assert result == {}


class TestApplyReviewedPromptDbWriteback:
    @pytest.mark.asyncio
    async def test_writes_back_extracted_blocks_to_db(self, monkeypatch):
        from evals.optimization_workflow_service import _apply_reviewed_prompt_and_validate

        sales_agent = SimpleNamespace(
            id="agent-1",
            organization_id="00000000-0000-0000-0000-000000000001",
            company_prompt_body="old company body",
            tools_policy_prompt="old tool preferences",
        )

        sa_repo = SimpleNamespace(
            get_by_organization_id=AsyncMock(return_value=sales_agent),
        )
        session = _make_mock_session()
        batch = SimpleNamespace(
            id="batch-1",
            optimization_run_id="run-1",
            dataset_names=["dataset-a"],
            status="applying_changes",
            aggregate_metrics={},
            workflow_config={
                "_entrypoint": "generate_changes",
                "mode": "batch_simulation",
                "enable_ab_test": False,
                "_approved_prompt_text": _UPDATED_PROMPT,
                "_review_artifacts": {
                    "updated_prompt": _UPDATED_PROMPT,
                    "original_prompt": _ORIGINAL_PROMPT,
                    "original_prompt_version": "42",
                    "diff_summary": "diff summary",
                    "impacted_db_fields": {
                        "c1": "company_prompt_body",
                        "c2": "tools_policy_prompt",
                    },
                },
            },
        )

        uploader = SimpleNamespace(upload_prompt=AsyncMock(return_value=(True, "99")))
        tracking = SimpleNamespace(
            update_run_prompt=AsyncMock(),
            update_run_status=AsyncMock(),
        )

        monkeypatch.setattr(
            "prompt_optimizer.services.prompt_uploader.PromptUploader",
            lambda: uploader,
        )
        monkeypatch.setattr(
            "prompt_optimizer.services.tracking_service.TrackingService",
            lambda: tracking,
        )
        monkeypatch.setattr(
            "prompt_optimizer.services.ab_test_service.ABTestService",
            lambda: SimpleNamespace(),
        )
        monkeypatch.setattr(
            "services.prompt_version_metadata_service.PromptVersionMetadataService",
            lambda: SimpleNamespace(upsert_metadata=AsyncMock()),
        )
        monkeypatch.setattr(
            "evals.batch_eval_service.load_org_prompt",
            lambda organization_id: (
                _ORIGINAL_PROMPT,
                SimpleNamespace(version="42"),
                "demo-prompt",
            ),
        )
        monkeypatch.setattr(
            "db.repositories.sales_agent_repository.SalesAgentRepository",
            lambda session: sa_repo,
        )
        _patch_persist_session(monkeypatch, batch)

        await _apply_reviewed_prompt_and_validate(
            session=session,
            batch=batch,
            organization_id="00000000-0000-0000-0000-000000000001",
            user_id="user-1",
        )

        sa_repo.get_by_organization_id.assert_awaited_once()
        assert "discovery questions" in sales_agent.company_prompt_body
        assert "clearer CTA" in sales_agent.company_prompt_body
        assert sales_agent.tools_policy_prompt == (
            "Updated org tool preferences that prefer slides for pricing."
        )

    @pytest.mark.asyncio
    async def test_locked_sections_never_written_to_db(self, monkeypatch):
        from evals.optimization_workflow_service import _apply_reviewed_prompt_and_validate

        original = """# HOBBES PROPRIETARY SECTION

## VOICE INTERACTION MECHANICS
Original locked content.
"""
        updated = """# HOBBES PROPRIETARY SECTION

## VOICE INTERACTION MECHANICS
Modified locked content.
"""

        sales_agent = SimpleNamespace(
            id="agent-1",
            organization_id="00000000-0000-0000-0000-000000000001",
        )
        sa_repo = SimpleNamespace(
            get_by_organization_id=AsyncMock(return_value=sales_agent),
        )
        session = _make_mock_session()
        batch = SimpleNamespace(
            id="batch-1",
            optimization_run_id="run-1",
            dataset_names=[],
            status="applying_changes",
            aggregate_metrics={},
            workflow_config={
                "enable_ab_test": False,
                "_approved_prompt_text": updated,
                "_review_artifacts": {
                    "updated_prompt": updated,
                    "original_prompt": original,
                    "original_prompt_version": "10",
                    "diff_summary": "",
                    "impacted_db_fields": {},
                },
            },
        )

        uploader = SimpleNamespace(upload_prompt=AsyncMock(return_value=(True, "11")))
        tracking = SimpleNamespace(
            update_run_prompt=AsyncMock(),
            update_run_status=AsyncMock(),
        )

        monkeypatch.setattr(
            "prompt_optimizer.services.prompt_uploader.PromptUploader",
            lambda: uploader,
        )
        monkeypatch.setattr(
            "prompt_optimizer.services.tracking_service.TrackingService",
            lambda: tracking,
        )
        monkeypatch.setattr(
            "prompt_optimizer.services.ab_test_service.ABTestService",
            lambda: SimpleNamespace(),
        )
        monkeypatch.setattr(
            "services.prompt_version_metadata_service.PromptVersionMetadataService",
            lambda: SimpleNamespace(upsert_metadata=AsyncMock()),
        )
        monkeypatch.setattr(
            "evals.batch_eval_service.load_org_prompt",
            lambda organization_id: (
                original,
                SimpleNamespace(version="10"),
                "demo-prompt",
            ),
        )
        monkeypatch.setattr(
            "db.repositories.sales_agent_repository.SalesAgentRepository",
            lambda session: sa_repo,
        )
        _patch_persist_session(monkeypatch, batch)

        await _apply_reviewed_prompt_and_validate(
            session=session,
            batch=batch,
            organization_id="00000000-0000-0000-0000-000000000001",
            user_id="user-1",
        )

        assert sa_repo.get_by_organization_id.await_count == 0


class TestBuildReviewArtifactsImpactedFields:
    def test_includes_impacted_db_fields(self):
        from evals.optimization_workflow_service import _build_review_artifacts

        change = _DumpableNamespace(
            change_id="c1",
            action="modify",
            section_name="COMPANY_CONTEXT_AND_COACHING_SECTION",
            section_header="# COMPANY CONTEXT AND COACHING SECTION",
            line_start=10,
            line_end=20,
            original_text="old",
            new_text="new",
            rationale="improve discovery",
            related_patterns=[],
            priority=2,
        )

        opt_result = SimpleNamespace(
            feedback_output=SimpleNamespace(
                summary="test", failure_patterns=[], severity_ranking=[]
            ),
            correction_output=SimpleNamespace(
                changes=[change],
                summary="test",
                warnings=[],
            ),
            rewriter_output=SimpleNamespace(
                diff_summary="test diff",
                diff_entries=[],
                original_prompt="old",
                updated_prompt="new",
                changes_applied=["c1"],
                changes_skipped=[],
            ),
            original_prompt="old",
            new_prompt="new",
            original_prompt_version="1",
        )

        artifacts = _build_review_artifacts(opt_result)
        assert artifacts["impacted_db_fields"]["c1"] == "company_prompt_body"

    def test_impacted_db_fields_excludes_locked(self):
        from evals.optimization_workflow_service import _build_review_artifacts

        change = _DumpableNamespace(
            change_id="c1",
            action="modify",
            section_name="HOBBES_PROPRIETARY_SECTION",
            section_header="# HOBBES PROPRIETARY SECTION",
            line_start=1,
            line_end=5,
            original_text="old",
            new_text="new",
            rationale="test",
            related_patterns=[],
            priority=2,
        )

        opt_result = SimpleNamespace(
            feedback_output=None,
            correction_output=SimpleNamespace(
                changes=[change], summary="test", warnings=[]
            ),
            rewriter_output=None,
            original_prompt="old",
            new_prompt="new",
            original_prompt_version="1",
        )

        artifacts = _build_review_artifacts(opt_result)
        assert artifacts["impacted_db_fields"] == {}
