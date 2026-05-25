from __future__ import annotations

from types import SimpleNamespace

import pytest

from db.repositories.people_profile_repository import PeopleProfileRepository

pytestmark = pytest.mark.unit


class _FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.flush_calls = 0

    def add(self, value: object) -> None:
        self.added.append(value)

    async def flush(self) -> None:
        self.flush_calls += 1


@pytest.mark.asyncio
async def test_upsert_after_session_creates_profile_with_contact_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = PeopleProfileRepository(_FakeSession())

    async def _no_existing(_org_id: str, _email: str):
        return None

    monkeypatch.setattr(repo, "get_by_org_and_email", _no_existing)

    profile = await repo.upsert_after_session(
        org_id="org-1",
        email="buyer@example.com",
        session_data={
            "last_seen_at": None,
            "duration_seconds": 42,
            "source": "widget",
            "location": "San Francisco, US",
            "name": "Taylor Buyer",
            "phone": "+1 415 555 0100",
            "business": "Acme",
        },
    )

    assert profile.email == "buyer@example.com"
    assert profile.name == "Taylor Buyer"
    assert profile.phone == "+1 415 555 0100"
    assert profile.business == "Acme"


@pytest.mark.asyncio
async def test_upsert_after_session_only_fills_blank_contact_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession()
    repo = PeopleProfileRepository(session)
    existing = SimpleNamespace(
        total_sessions=2,
        total_time_spent_seconds=100,
        last_seen_at=None,
        last_source=None,
        last_location=None,
        qualification_status=None,
        buying_intent=None,
        name="Existing Name",
        phone=None,
        business="Existing Business",
    )

    async def _existing(_org_id: str, _email: str):
        return existing

    monkeypatch.setattr(repo, "get_by_org_and_email", _existing)

    profile = await repo.upsert_after_session(
        org_id="org-1",
        email="buyer@example.com",
        session_data={
            "last_seen_at": None,
            "duration_seconds": 25,
            "source": None,
            "location": None,
            "name": "New Name",
            "phone": "+1 415 555 0100",
            "business": "New Business",
        },
    )

    assert profile.name == "Existing Name"
    assert profile.phone == "+1 415 555 0100"
    assert profile.business == "Existing Business"
