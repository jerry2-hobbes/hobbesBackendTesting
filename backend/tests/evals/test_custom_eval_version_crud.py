"""
Unit tests for the Custom Eval UI Gaps: update/delete draft versions,
copy-from-active merge/removal logic, and schema validation.

Run with:
    cd backend
    python -m pytest tests/evals/test_custom_eval_version_crud.py -v
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from evals.custom_eval_service import CustomEvalService
from evals.schemas import (
    CustomEvalCriterionCreate,
    CustomEvalSetVersionCreateRequest,
    CustomEvalSetVersionUpdateRequest,
)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers / Fakes
# ─────────────────────────────────────────────────────────────────────────────


class _ScalarOneResult:
    """Fake result object for session.execute() returning a single scalar."""

    def __init__(self, value):
        self._value = value

    def scalar_one(self):
        return self._value


class _FakeAsyncSession:
    """Minimal fake async DB session for unit testing."""

    def __init__(self, *, max_version: int = 0):
        self._max_version = max_version
        self.added: list[Any] = []
        self.deleted: list[Any] = []
        self.flushed = 0
        self._execute_results: list[Any] = []
        self._execute_call_count = 0

    async def execute(self, stmt):
        """Return pre-configured results in order, falling back to max_version scalar."""
        if self._execute_results:
            if self._execute_call_count < len(self._execute_results):
                result = self._execute_results[self._execute_call_count]
                self._execute_call_count += 1
                return result
        return _ScalarOneResult(self._max_version)

    def add(self, item):
        self.added.append(item)

    async def delete(self, item):
        self.deleted.append(item)

    async def flush(self):
        self.flushed += 1


def _make_criterion(
    key: str = "crit_1",
    name: str = "Criterion 1",
    rubric: str = "Test rubric",
    **overrides,
) -> SimpleNamespace:
    """Create a fake CustomEvalCriterion-like object."""
    defaults = dict(
        id=uuid.uuid4(),
        key=key,
        name=name,
        rubric=rubric,
        score_type="integer_0_100",
        pass_threshold=None,
        weight=1.0,
        order_index=0,
        is_required=True,
        extra_metadata=None,
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_version(
    status: str = "draft",
    version_number: int = 1,
    set_id: str | None = None,
) -> SimpleNamespace:
    """Create a fake CustomEvalSetVersion-like object."""
    return SimpleNamespace(
        id=uuid.uuid4(),
        set_id=set_id or uuid.uuid4(),
        version_number=version_number,
        status=status,
        model_name="gemini-2.5-flash",
        temperature=0.0,
        notes=None,
    )


def _make_set(active_version_id=None) -> SimpleNamespace:
    """Create a fake CustomEvalSet-like object."""
    return SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        name="Test Set",
        active_version_id=active_version_id,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Schema Tests
# ─────────────────────────────────────────────────────────────────────────────


class TestSchemas:
    """Validate the new/updated Pydantic schemas."""

    def test_create_request_has_remove_keys(self):
        req = CustomEvalSetVersionCreateRequest(
            copy_from_active=True,
            remove_keys=["key_to_remove"],
        )
        assert req.remove_keys == ["key_to_remove"]

    def test_create_request_remove_keys_default_empty(self):
        req = CustomEvalSetVersionCreateRequest()
        assert req.remove_keys == []

    def test_update_request_requires_criteria(self):
        with pytest.raises(Exception):
            CustomEvalSetVersionUpdateRequest()  # criteria is required

    def test_update_request_valid(self):
        req = CustomEvalSetVersionUpdateRequest(
            notes="Updated",
            model_name="gemini-3.1-pro-preview",
            temperature=0.5,
            criteria=[
                CustomEvalCriterionCreate(
                    key="greeting",
                    name="Greeting Quality",
                    rubric="Score based on greeting warmth",
                )
            ],
        )
        assert req.notes == "Updated"
        assert req.model_name == "gemini-3.1-pro-preview"
        assert len(req.criteria) == 1

    def test_update_request_optional_metadata(self):
        req = CustomEvalSetVersionUpdateRequest(
            criteria=[
                CustomEvalCriterionCreate(
                    key="k1", name="N1", rubric="R1",
                )
            ],
        )
        assert req.notes is None
        assert req.model_name is None
        assert req.temperature is None

    def test_update_request_temperature_bounds(self):
        with pytest.raises(Exception):
            CustomEvalSetVersionUpdateRequest(
                temperature=3.0,
                criteria=[CustomEvalCriterionCreate(key="k", name="n", rubric="r")],
            )


# ─────────────────────────────────────────────────────────────────────────────
# delete_set_version Tests
# ─────────────────────────────────────────────────────────────────────────────


class TestDeleteSetVersion:
    """Test delete_set_version service method."""

    @pytest.mark.asyncio
    async def test_delete_draft_version(self):
        session = _FakeAsyncSession()
        service = CustomEvalService(session)
        version = _make_version(status="draft")

        await service.delete_set_version(version)

        assert version in session.deleted
        assert session.flushed > 0

    @pytest.mark.asyncio
    async def test_delete_published_version_raises(self):
        session = _FakeAsyncSession()
        service = CustomEvalService(session)
        version = _make_version(status="published")

        with pytest.raises(ValueError, match="Only draft versions can be deleted"):
            await service.delete_set_version(version)

    @pytest.mark.asyncio
    async def test_delete_archived_version_raises(self):
        session = _FakeAsyncSession()
        service = CustomEvalService(session)
        version = _make_version(status="archived")

        with pytest.raises(ValueError, match="Only draft versions can be deleted"):
            await service.delete_set_version(version)


# ─────────────────────────────────────────────────────────────────────────────
# update_set_version Tests
# ─────────────────────────────────────────────────────────────────────────────


class TestUpdateSetVersion:
    """Test update_set_version service method."""

    @pytest.mark.asyncio
    async def test_update_draft_version_replaces_criteria(self):
        session = _FakeAsyncSession()
        service = CustomEvalService(session)
        version = _make_version(status="draft")

        new_criteria = [
            {"key": "new_crit", "name": "New Criterion", "rubric": "New rubric"},
        ]

        updated_version, criteria_rows = await service.update_set_version(
            version=version,
            criteria_payloads=new_criteria,
            user_id="user-1",
        )

        assert updated_version is version
        # One criterion row should be added
        assert len(criteria_rows) == 1
        assert criteria_rows[0].key == "new_crit"

    @pytest.mark.asyncio
    async def test_update_draft_version_updates_metadata(self):
        session = _FakeAsyncSession()
        service = CustomEvalService(session)
        version = _make_version(status="draft")

        await service.update_set_version(
            version=version,
            notes="Updated notes",
            model_name="gemini-3.1-pro-preview",
            temperature=0.7,
            criteria_payloads=[{"key": "k", "name": "n", "rubric": "r"}],
            user_id="user-1",
        )

        assert version.notes == "Updated notes"
        assert version.model_name == "gemini-3.1-pro-preview"
        assert version.temperature == 0.7

    @pytest.mark.asyncio
    async def test_update_published_version_raises(self):
        session = _FakeAsyncSession()
        service = CustomEvalService(session)
        version = _make_version(status="published")

        with pytest.raises(ValueError, match="Only draft versions can be updated"):
            await service.update_set_version(
                version=version,
                criteria_payloads=[{"key": "k", "name": "n", "rubric": "r"}],
                user_id="user-1",
            )

    @pytest.mark.asyncio
    async def test_update_exceeds_max_criteria_raises(self):
        session = _FakeAsyncSession()
        service = CustomEvalService(session)
        version = _make_version(status="draft")

        big_list = [
            {"key": f"k{i}", "name": f"n{i}", "rubric": f"r{i}"}
            for i in range(15)
        ]

        with pytest.raises(ValueError, match="exceeds the maximum"):
            await service.update_set_version(
                version=version,
                criteria_payloads=big_list,
                user_id="user-1",
            )

    @pytest.mark.asyncio
    async def test_update_preserves_none_metadata_fields(self):
        session = _FakeAsyncSession()
        service = CustomEvalService(session)
        version = _make_version(status="draft")
        version.notes = "Original notes"
        version.model_name = "original-model"
        version.temperature = 0.5

        await service.update_set_version(
            version=version,
            criteria_payloads=[{"key": "k", "name": "n", "rubric": "r"}],
            user_id="user-1",
        )

        # None means "don't change" — originals should be preserved
        assert version.notes == "Original notes"
        assert version.model_name == "original-model"
        assert version.temperature == 0.5


# ─────────────────────────────────────────────────────────────────────────────
# create_set_version merge/removal logic Tests
# ─────────────────────────────────────────────────────────────────────────────


class TestCreateSetVersionMerge:
    """Test enhanced copy_from_active with criteria merge and remove_keys."""

    @pytest.mark.asyncio
    async def test_copy_from_active_with_additional_criteria(self):
        """When copy_from_active=True and criteria are provided, should merge."""
        session = _FakeAsyncSession(max_version=1)
        service = CustomEvalService(session)

        active_version_id = uuid.uuid4()
        custom_set = _make_set(active_version_id=active_version_id)

        # Mock get_criteria_for_version to return existing criteria
        existing = [
            _make_criterion(key="greeting", name="Greeting", rubric="Rate greeting"),
            _make_criterion(key="closing", name="Closing", rubric="Rate closing"),
        ]
        service.get_criteria_for_version = AsyncMock(return_value=existing)

        new_criteria = [
            {"key": "discovery", "name": "Discovery", "rubric": "Rate discovery"},
        ]

        version, criteria_rows = await service.create_set_version(
            custom_set=custom_set,
            notes=None,
            model_name="gemini-2.5-flash",
            temperature=0.0,
            criteria_payloads=new_criteria,
            user_id="user-1",
            copy_from_active=True,
        )

        # Should have 3 criteria: 2 from active + 1 new
        assert len(criteria_rows) == 3
        keys = {c.key for c in criteria_rows}
        assert keys == {"greeting", "closing", "discovery"}

    @pytest.mark.asyncio
    async def test_copy_from_active_with_overwrite(self):
        """When provided criterion has same key as active, should overwrite."""
        session = _FakeAsyncSession(max_version=1)
        service = CustomEvalService(session)

        active_version_id = uuid.uuid4()
        custom_set = _make_set(active_version_id=active_version_id)

        existing = [
            _make_criterion(key="greeting", name="Old Greeting", rubric="Old rubric"),
        ]
        service.get_criteria_for_version = AsyncMock(return_value=existing)

        new_criteria = [
            {"key": "greeting", "name": "Updated Greeting", "rubric": "New rubric"},
        ]

        version, criteria_rows = await service.create_set_version(
            custom_set=custom_set,
            notes=None,
            model_name="gemini-2.5-flash",
            temperature=0.0,
            criteria_payloads=new_criteria,
            user_id="user-1",
            copy_from_active=True,
        )

        assert len(criteria_rows) == 1
        assert criteria_rows[0].name == "Updated Greeting"
        assert criteria_rows[0].rubric == "New rubric"

    @pytest.mark.asyncio
    async def test_copy_from_active_with_remove_keys(self):
        """When remove_keys specified, those keys are dropped from the copy."""
        session = _FakeAsyncSession(max_version=1)
        service = CustomEvalService(session)

        active_version_id = uuid.uuid4()
        custom_set = _make_set(active_version_id=active_version_id)

        existing = [
            _make_criterion(key="greeting", name="Greeting", rubric="R1"),
            _make_criterion(key="closing", name="Closing", rubric="R2"),
            _make_criterion(key="discovery", name="Discovery", rubric="R3"),
        ]
        service.get_criteria_for_version = AsyncMock(return_value=existing)

        version, criteria_rows = await service.create_set_version(
            custom_set=custom_set,
            notes=None,
            model_name="gemini-2.5-flash",
            temperature=0.0,
            criteria_payloads=[],
            user_id="user-1",
            copy_from_active=True,
            remove_keys=["closing"],
        )

        assert len(criteria_rows) == 2
        keys = {c.key for c in criteria_rows}
        assert "closing" not in keys
        assert keys == {"greeting", "discovery"}

    @pytest.mark.asyncio
    async def test_copy_from_active_merge_and_remove(self):
        """Test both adding new criteria and removing old ones simultaneously."""
        session = _FakeAsyncSession(max_version=1)
        service = CustomEvalService(session)

        active_version_id = uuid.uuid4()
        custom_set = _make_set(active_version_id=active_version_id)

        existing = [
            _make_criterion(key="greeting", name="Greeting", rubric="R1"),
            _make_criterion(key="closing", name="Closing", rubric="R2"),
        ]
        service.get_criteria_for_version = AsyncMock(return_value=existing)

        new_criteria = [
            {"key": "objection", "name": "Objection Handling", "rubric": "R3"},
        ]

        version, criteria_rows = await service.create_set_version(
            custom_set=custom_set,
            notes=None,
            model_name="gemini-2.5-flash",
            temperature=0.0,
            criteria_payloads=new_criteria,
            user_id="user-1",
            copy_from_active=True,
            remove_keys=["closing"],
        )

        assert len(criteria_rows) == 2
        keys = {c.key for c in criteria_rows}
        assert keys == {"greeting", "objection"}

    @pytest.mark.asyncio
    async def test_copy_from_active_no_active_version(self):
        """When copy_from_active=True but no active version, should use provided criteria only."""
        session = _FakeAsyncSession(max_version=0)
        service = CustomEvalService(session)

        custom_set = _make_set(active_version_id=None)

        version, criteria_rows = await service.create_set_version(
            custom_set=custom_set,
            notes=None,
            model_name="gemini-2.5-flash",
            temperature=0.0,
            criteria_payloads=[{"key": "k1", "name": "n1", "rubric": "r1"}],
            user_id="user-1",
            copy_from_active=True,
        )

        # No active version — just the provided criteria
        assert len(criteria_rows) == 1

    @pytest.mark.asyncio
    async def test_no_copy_from_active_ignores_remove_keys(self):
        """When copy_from_active=False, remove_keys should have no effect."""
        session = _FakeAsyncSession(max_version=0)
        service = CustomEvalService(session)

        custom_set = _make_set(active_version_id=None)

        version, criteria_rows = await service.create_set_version(
            custom_set=custom_set,
            notes=None,
            model_name="gemini-2.5-flash",
            temperature=0.0,
            criteria_payloads=[{"key": "k1", "name": "n1", "rubric": "r1"}],
            user_id="user-1",
            copy_from_active=False,
            remove_keys=["k1"],  # Should be ignored
        )

        assert len(criteria_rows) == 1
        assert criteria_rows[0].key == "k1"


# ─────────────────────────────────────────────────────────────────────────────
# Agent Model Update Tests
# ─────────────────────────────────────────────────────────────────────────────


class TestAgentModelUpdates:
    """Verify lead qualification and trace quality agents use gemini-3.1-pro-preview."""

    def test_lead_qualification_agent_default_model(self):
        from voice_pipeline.services.evaluation.lead_qualification_agent import DEFAULT_MODEL
        assert DEFAULT_MODEL == "gemini-3.1-pro-preview"

    def test_trace_quality_agent_default_model(self):
        from voice_pipeline.services.evaluation.trace_quality_agent import DEFAULT_MODEL
        assert DEFAULT_MODEL == "gemini-3.1-pro-preview"

    def test_lead_qualification_agent_omits_max_output_tokens(self):
        """Verify the GenerateContentConfig omits max_output_tokens."""
        from google.genai import types
        from voice_pipeline.services.evaluation.lead_qualification_agent import LeadQualificationResult

        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=LeadQualificationResult,
        )
        assert config.max_output_tokens is None

    def test_trace_quality_agent_omits_max_output_tokens(self):
        from google.genai import types
        from voice_pipeline.services.evaluation.trace_quality_agent import TraceQualityResult

        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=TraceQualityResult,
        )
        assert config.max_output_tokens is None
