from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from evals.batch_scoring_router import (
    _acquire_trigger_serialization_lock,
    _cleanup_or_raise_inflight_runs,
)


class _ScalarBoolResult:
    def __init__(self, value: bool):
        self._value = value

    def scalar(self) -> bool:
        return self._value


class _ScalarsResult:
    def __init__(self, values):
        self._values = list(values)

    def scalars(self):
        return self

    def all(self):
        return self._values


class _FakeSession:
    def __init__(
        self,
        *,
        dialect_name: str = "postgresql",
        lock_acquired: bool = True,
        inflight_runs=None,
    ):
        self.bind = SimpleNamespace(dialect=SimpleNamespace(name=dialect_name))
        self.lock_acquired = lock_acquired
        self.inflight_runs = list(inflight_runs or [])
        self.execute_calls = []
        self.flushes = 0
        self.commits = 0

    async def execute(self, stmt, params=None):
        self.execute_calls.append((stmt, params))
        if params and "lock_namespace" in params:
            return _ScalarBoolResult(self.lock_acquired)
        return _ScalarsResult(self.inflight_runs)

    async def flush(self):
        self.flushes += 1

    async def commit(self):
        self.commits += 1


@pytest.mark.asyncio
async def test_acquire_trigger_lock_raises_when_lock_not_acquired():
    session = _FakeSession(lock_acquired=False)

    with pytest.raises(HTTPException) as exc:
        await _acquire_trigger_serialization_lock(
            session,
            organization_id="org-1",
        )

    assert exc.value.status_code == 409
    assert "already being processed" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_acquire_trigger_lock_skips_for_non_postgres():
    session = _FakeSession(dialect_name="sqlite")

    await _acquire_trigger_serialization_lock(
        session,
        organization_id="org-1",
    )

    assert session.execute_calls == []


@pytest.mark.asyncio
async def test_cleanup_marks_stale_runs_failed_and_flushes():
    now = datetime.now(timezone.utc)
    stale_run = SimpleNamespace(
        id="run-1",
        status="running",
        started_at=now - timedelta(minutes=45),
        created_at=now - timedelta(minutes=45),
        error_message=None,
        completed_at=None,
    )
    session = _FakeSession(inflight_runs=[stale_run])

    await _cleanup_or_raise_inflight_runs(
        session,
        organization_id="org-1",
    )

    assert stale_run.status == "failed"
    assert "Stale running run forcefully terminated" in (stale_run.error_message or "")
    assert stale_run.completed_at is not None
    assert session.flushes == 1
    assert session.commits == 0


@pytest.mark.asyncio
async def test_cleanup_raises_for_fresh_inflight_run():
    now = datetime.now(timezone.utc)
    fresh_run = SimpleNamespace(
        id="run-2",
        status="pending",
        started_at=now - timedelta(minutes=1),
        created_at=now - timedelta(minutes=1),
        error_message=None,
        completed_at=None,
    )
    session = _FakeSession(inflight_runs=[fresh_run])

    with pytest.raises(HTTPException) as exc:
        await _cleanup_or_raise_inflight_runs(
            session,
            organization_id="org-1",
        )

    assert exc.value.status_code == 409
    assert "already in progress" in str(exc.value.detail)
    assert session.flushes == 0
