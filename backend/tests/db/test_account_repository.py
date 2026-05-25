"""Unit tests for AccountRepository.upsert_after_session aggregate logic.

These tests use a fake AsyncSession to focus on the aggregation contract
without requiring a real PostgreSQL instance. Full integration coverage
lives in higher-level tests.
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from db.repositories.account_repository import AccountRepository


class _FakeSession:
    def __init__(self, people_agg, booked_count, existing=None):
        self._people_agg = people_agg
        self._booked_count = booked_count
        self._existing = existing
        self.added: list[object] = []
        self.flush_calls = 0
        self._call_index = 0

    async def execute(self, query):  # noqa: ARG002 — query is opaque here
        # Return people aggregate first, booked count second. The repo
        # implementation issues exactly two queries inside upsert_after_session
        # before any other lookups occur in this test scenario.
        self._call_index += 1
        if self._call_index == 1:
            row = SimpleNamespace(
                total_users=self._people_agg["total_users"],
                total_sessions=self._people_agg["total_sessions"],
                total_time=self._people_agg["total_time_spent_seconds"],
                high_intent_users=self._people_agg["high_intent_users"],
                qualified_users=self._people_agg["qualified_users"],
                last_seen_at=self._people_agg["last_seen_at"],
            )
            return _OneResult(row)
        # second call -> booked count scalar
        return _ScalarResult(self._booked_count)

    def add(self, value):
        self.added.append(value)

    async def flush(self):
        self.flush_calls += 1


class _OneResult:
    def __init__(self, row):
        self._row = row

    def one(self):
        return self._row


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one(self):
        return self._value


@pytest.mark.asyncio
async def test_upsert_creates_account_when_missing(monkeypatch):
    last_seen = datetime.now(timezone.utc)
    fake = _FakeSession(
        people_agg={
            "total_users": 3,
            "total_sessions": 12,
            "total_time_spent_seconds": 4500,
            "high_intent_users": 1,
            "qualified_users": 2,
            "last_seen_at": last_seen,
        },
        booked_count=4,
        existing=None,
    )
    repo = AccountRepository(fake)

    async def _no_existing(_org_id, _domain):
        return None

    monkeypatch.setattr(repo, "get_by_org_and_domain", _no_existing)

    account = await repo.upsert_after_session(
        org_id="org-1", account_domain="salesforce.com"
    )

    assert account.account_domain == "salesforce.com"
    assert account.organization_id == "org-1"
    assert account.total_users == 3
    assert account.total_sessions == 12
    assert account.booked_sessions == 4
    assert account.total_time_spent_seconds == 4500
    assert account.high_intent_users == 1
    assert account.qualified_users == 2
    assert account.last_seen_at == last_seen
    assert fake.added and fake.added[0] is account
    assert fake.flush_calls >= 1


@pytest.mark.asyncio
async def test_upsert_updates_existing_account(monkeypatch):
    last_seen = datetime.now(timezone.utc)
    fake = _FakeSession(
        people_agg={
            "total_users": 5,
            "total_sessions": 25,
            "total_time_spent_seconds": 9000,
            "high_intent_users": 2,
            "qualified_users": 3,
            "last_seen_at": last_seen,
        },
        booked_count=7,
    )

    existing = SimpleNamespace(
        total_users=2,
        total_sessions=10,
        booked_sessions=1,
        total_time_spent_seconds=1000,
        high_intent_users=0,
        qualified_users=1,
        last_seen_at=None,
        company_name="Salesforce",
        enrichment_status="enriched",
    )

    repo = AccountRepository(fake)

    async def _existing(_org_id, _domain):
        return existing

    monkeypatch.setattr(repo, "get_by_org_and_domain", _existing)

    account = await repo.upsert_after_session(
        org_id="org-1", account_domain="salesforce.com"
    )

    # Aggregates updated, enrichment fields preserved.
    assert account is existing
    assert existing.total_users == 5
    assert existing.total_sessions == 25
    assert existing.booked_sessions == 7
    assert existing.total_time_spent_seconds == 9000
    assert existing.high_intent_users == 2
    assert existing.qualified_users == 3
    assert existing.last_seen_at == last_seen
    assert existing.company_name == "Salesforce"  # untouched
    assert existing.enrichment_status == "enriched"  # untouched


@pytest.mark.asyncio
async def test_upsert_rejects_empty_domain():
    fake = _FakeSession(people_agg={}, booked_count=0)
    repo = AccountRepository(fake)
    with pytest.raises(ValueError):
        await repo.upsert_after_session(org_id="org-1", account_domain="")
