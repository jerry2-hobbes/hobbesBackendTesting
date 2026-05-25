"""Unit tests for :class:`PresentationRepository` behavior changes.

The repository uses SQLAlchemy under the hood, so full integration testing
would require an in-memory DB. These tests cover the application-level
behavior we care about for multi-deck support by monkey-patching the DB
surface with controllable fakes.
"""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest

from db.repositories.presentation_repository import PresentationRepository

pytestmark = pytest.mark.unit


@dataclass
class _StubDeck:
    id: UUID
    organization_id: UUID
    title: str
    total_slides: int
    is_active: bool
    filename: str = "deck.pptx"
    description: str | None = None
    storage_path: str = "org/deck.pptx"
    created_at: object | None = None
    updated_at: object | None = None


class _FakeSession:
    """Minimal ``AsyncSession`` facade for repository unit tests."""

    def __init__(self) -> None:
        self.flush_calls = 0
        self.refresh_calls = 0

    async def flush(self) -> None:
        self.flush_calls += 1

    async def refresh(self, _target) -> None:
        self.refresh_calls += 1


def _build_repo(decks: list[_StubDeck]) -> PresentationRepository:
    """Build a repository with its read paths wired to a stub deck list."""
    repo = PresentationRepository(_FakeSession())

    async def _fake_get_active_decks(
        organization_id: UUID,
        include_slides: bool = True,
    ) -> list[_StubDeck]:
        return [d for d in decks if d.organization_id == organization_id and d.is_active]

    async def _fake_get_by_id(deck_id):
        for deck in decks:
            if deck.id == deck_id:
                return deck
        return None

    # Patch the specific methods we depend on; other method bodies remain
    # untouched so we exercise the real activate/deactivate code paths.
    repo.get_active_decks_for_organization = _fake_get_active_decks  # type: ignore[method-assign]
    repo.get_by_id = _fake_get_by_id  # type: ignore[method-assign]
    return repo


@pytest.mark.asyncio
async def test_shim_returns_first_active_deck() -> None:
    org_id = uuid4()
    deck_a = _StubDeck(id=uuid4(), organization_id=org_id, title="A", total_slides=5, is_active=True)
    deck_b = _StubDeck(id=uuid4(), organization_id=org_id, title="B", total_slides=5, is_active=True)

    repo = _build_repo([deck_a, deck_b])

    result = await repo.get_active_deck_for_organization(org_id)
    assert result is deck_a  # Matches the first active entry; order-preserved.


@pytest.mark.asyncio
async def test_shim_returns_none_when_no_active_decks() -> None:
    org_id = uuid4()
    inactive = _StubDeck(
        id=uuid4(), organization_id=org_id, title="X", total_slides=5, is_active=False
    )
    repo = _build_repo([inactive])

    result = await repo.get_active_deck_for_organization(org_id)
    assert result is None


@pytest.mark.asyncio
async def test_activate_deck_idempotent_when_already_active() -> None:
    org_id = uuid4()
    active = _StubDeck(id=uuid4(), organization_id=org_id, title="A", total_slides=5, is_active=True)
    sibling = _StubDeck(id=uuid4(), organization_id=org_id, title="B", total_slides=5, is_active=True)
    repo = _build_repo([active, sibling])

    result = await repo.activate_deck(active.id, org_id)
    assert result is active
    # Sibling untouched.
    assert sibling.is_active is True
    # No needless flush when already active.
    assert repo.session.flush_calls == 0


@pytest.mark.asyncio
async def test_activate_deck_turns_inactive_on_without_touching_siblings() -> None:
    org_id = uuid4()
    target = _StubDeck(id=uuid4(), organization_id=org_id, title="A", total_slides=5, is_active=False)
    sibling = _StubDeck(id=uuid4(), organization_id=org_id, title="B", total_slides=5, is_active=True)
    repo = _build_repo([target, sibling])

    result = await repo.activate_deck(target.id, org_id)
    assert result is target
    assert target.is_active is True
    assert sibling.is_active is True  # critical: sibling MUST NOT be deactivated
    assert repo.session.flush_calls == 1


@pytest.mark.asyncio
async def test_activate_deck_returns_none_for_wrong_org() -> None:
    org_a = uuid4()
    org_b = uuid4()
    deck = _StubDeck(id=uuid4(), organization_id=org_a, title="A", total_slides=5, is_active=False)
    repo = _build_repo([deck])

    result = await repo.activate_deck(deck.id, org_b)
    assert result is None
    assert deck.is_active is False


@pytest.mark.asyncio
async def test_activate_deck_returns_none_for_missing_deck() -> None:
    repo = _build_repo([])
    result = await repo.activate_deck(uuid4(), uuid4())
    assert result is None


@pytest.mark.asyncio
async def test_deactivate_deck_turns_off_without_touching_siblings() -> None:
    org_id = uuid4()
    target = _StubDeck(id=uuid4(), organization_id=org_id, title="A", total_slides=5, is_active=True)
    sibling = _StubDeck(id=uuid4(), organization_id=org_id, title="B", total_slides=5, is_active=True)
    repo = _build_repo([target, sibling])

    result = await repo.deactivate_deck(target.id, org_id)
    assert result is target
    assert target.is_active is False
    # Sibling remains active.
    assert sibling.is_active is True
    assert repo.session.flush_calls == 1


@pytest.mark.asyncio
async def test_deactivate_deck_idempotent_when_already_inactive() -> None:
    org_id = uuid4()
    target = _StubDeck(id=uuid4(), organization_id=org_id, title="A", total_slides=5, is_active=False)
    repo = _build_repo([target])

    result = await repo.deactivate_deck(target.id, org_id)
    assert result is target
    assert target.is_active is False
    assert repo.session.flush_calls == 0


@pytest.mark.asyncio
async def test_deactivate_deck_returns_none_for_wrong_org() -> None:
    org_a = uuid4()
    org_b = uuid4()
    deck = _StubDeck(id=uuid4(), organization_id=org_a, title="A", total_slides=5, is_active=True)
    repo = _build_repo([deck])

    result = await repo.deactivate_deck(deck.id, org_b)
    assert result is None
    assert deck.is_active is True
