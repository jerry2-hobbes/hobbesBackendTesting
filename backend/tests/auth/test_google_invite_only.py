from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from auth.services import AuthService
from auth.schemas import UserCreate
from auth.supabase_auth import SupabaseAuthService


class _StubUserRepo:
    def __init__(self, *, user_by_uid=None, user_by_email=None):
        self._user_by_uid = user_by_uid
        self._user_by_email = user_by_email
        self.created_payload = None
        self.updated_payload = None

    async def get_by_firebase_uid(self, _uid):
        return self._user_by_uid

    async def get_by_email(self, _email):
        return self._user_by_email

    async def email_exists(self, _email):
        return False

    async def create_user(self, payload):
        self.created_payload = payload
        now = datetime.now(timezone.utc)
        return SimpleNamespace(
            id=uuid4(),
            email=payload["email"],
            display_name=payload.get("display_name"),
            photo_url=payload.get("photo_url"),
            timezone=payload.get("timezone") or "America/New_York",
            created_at=now,
            updated_at=now,
        )

    async def update_user(self, user_id, payload):
        self.updated_payload = (user_id, payload)
        now = datetime.now(timezone.utc)
        return SimpleNamespace(
            id=user_id,
            email="existing@example.com",
            display_name=payload.get("display_name"),
            photo_url=payload.get("photo_url"),
            timezone="America/New_York",
            created_at=now,
            updated_at=now,
        )


class _StubInvitationRepo:
    def __init__(self, *, valid=True, invitation_email=None):
        self.valid = valid
        self.invitation_email = invitation_email
        self.accepted_invitation_id = None

    async def validate_invitation_token(self, _token):
        if not self.valid:
            return {"valid": False, "invitation": None}
        return {
            "valid": True,
            "invitation": {
                "email": self.invitation_email,
            },
        }

    async def get_invitation_by_token(self, _token):
        return SimpleNamespace(id=uuid4(), organization_id=uuid4(), role="member")

    async def accept_invitation(self, invitation_id):
        self.accepted_invitation_id = invitation_id


class _StubMemberRepo:
    def __init__(self):
        self.added = []

    async def get_member_by_user_and_org(self, _user_id, _org_id):
        return None

    async def add_member(self, org_id, user_id, role):
        self.added.append((org_id, user_id, role))

    async def get_user_memberships(self, _user_id):
        return []


def _build_service():
    service = AuthService.__new__(AuthService)
    service.user_repo = _StubUserRepo()
    service.invitation_repo = _StubInvitationRepo(valid=True, invitation_email="new@example.com")
    service.member_repo = _StubMemberRepo()
    return service


@pytest.mark.asyncio
async def test_resolve_google_user_blocks_uninvited_new_user():
    service = _build_service()

    with pytest.raises(ValueError, match="No account found with this Google account"):
        await service._resolve_google_user(
            supabase_user_id="supabase-uid",
            email="new@example.com",
            display_name="New User",
            photo_url=None,
            invitation_token=None,
            context="login",
            is_new_supabase_user=False,
        )

    assert service.user_repo.created_payload is None
    assert service.member_repo.added == []


@pytest.mark.asyncio
async def test_resolve_google_user_allows_invited_new_user_and_adds_membership():
    service = _build_service()

    response = await service._resolve_google_user(
        supabase_user_id="supabase-uid",
        email="new@example.com",
        display_name="New User",
        photo_url="https://example.com/avatar.png",
        invitation_token="invite-token",
        context="signup",
        is_new_supabase_user=True,
    )

    assert response.email == "new@example.com"
    assert service.user_repo.created_payload is not None
    assert service.member_repo.added, "Expected invited user to be added to invited org"
    assert service.invitation_repo.accepted_invitation_id is not None


@pytest.mark.asyncio
async def test_resolve_google_user_allows_existing_user_without_invitation():
    existing_user = SimpleNamespace(
        id=uuid4(),
        email="existing@example.com",
        display_name="Existing User",
        photo_url=None,
        timezone="America/New_York",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    service = _build_service()
    service.user_repo = _StubUserRepo(user_by_uid=existing_user)

    response = await service._resolve_google_user(
        supabase_user_id="supabase-uid",
        email="existing@example.com",
        display_name="Existing User",
        photo_url=None,
        invitation_token=None,
        context="login",
        is_new_supabase_user=False,
    )

    assert response.email == "existing@example.com"
    assert service.user_repo.created_payload is None
    assert service.member_repo.added == []


@pytest.mark.asyncio
async def test_sign_up_requires_invitation_token():
    service = _build_service()

    with pytest.raises(ValueError, match="invitation link is required"):
        await service.sign_up(
            UserCreate(
                email="new@example.com",
                display_name="New User",
                invitation_token=None,
            )
        )


@pytest.mark.asyncio
async def test_demo_auth_token_returns_demo_user_without_supabase(monkeypatch):
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DEMO_AUTH_TOKEN", "demo-token")
    monkeypatch.setenv("DEMO_AUTH_EMAIL", "demo@hihobbes.com")
    monkeypatch.setenv("DEMO_AUTH_ORGANIZATION_ID", "e8520687-c73b-4331-a6c1-e2fc534cdc20")

    service = AuthService.__new__(AuthService)
    service.session = None
    service.user_repo = _StubUserRepo()
    service.member_repo = _StubMemberRepo()

    response = await service.get_current_user("demo-token")

    assert response is not None
    assert str(response.id) == "00000000-0000-0000-0000-000000000001"
    assert response.email == "demo@hihobbes.com"
    assert response.organizations[0]["organization_id"] == "e8520687-c73b-4331-a6c1-e2fc534cdc20"


def test_supabase_auth_allows_missing_supabase_env_only_for_non_prod_demo(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_KEY", raising=False)
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DEMO_AUTH_BYPASS", "true")

    service = SupabaseAuthService()

    assert service.supabase is None
    assert service.admin_supabase is None


def test_supabase_auth_requires_env_in_prod_even_with_demo_bypass(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_KEY", raising=False)
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("DEMO_AUTH_BYPASS", "true")

    with pytest.raises(ValueError, match="SUPABASE_URL and SUPABASE_ANON_KEY"):
        SupabaseAuthService()
