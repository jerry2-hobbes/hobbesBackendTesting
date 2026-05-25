from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from daytona_demo.customer_recipe_persistence import CustomerDemoRecipePersistenceService
from daytona_demo.schemas import CustomerDemoRecipeDraftCreateRequest
from db.models.customer_demo_recipe import CustomerDemoRecipeRecord, CustomerDemoRecipeVersion
from db.repositories.customer_demo_recipe_repository import CustomerDemoRecipeRepository


class _ScalarResult:
    def __init__(self, value: int) -> None:
        self.value = value

    def scalar_one(self) -> int:
        return self.value


class _FakeSession:
    def __init__(self, *, latest_version_number: int = 0) -> None:
        self.latest_version_number = latest_version_number
        self.added: list[object] = []
        self.flush_calls = 0
        self.refresh_calls = 0
        self.execute_calls = 0

    def add(self, value: object) -> None:
        self.added.append(value)

    async def flush(self) -> None:
        self.flush_calls += 1

    async def refresh(self, _target: object) -> None:
        self.refresh_calls += 1

    async def execute(self, _statement: object) -> _ScalarResult:
        self.execute_calls += 1
        return _ScalarResult(self.latest_version_number)


@pytest.mark.asyncio
async def test_repository_create_draft_normalizes_key_and_copies_metadata() -> None:
    session = _FakeSession()
    repo = CustomerDemoRecipeRepository(session)
    metadata = {"labels": ["draft"], "analysis": {"source": "repo"}}

    record = await repo.create_draft(
        organization_id=uuid4(),
        recipe_key="  Acme-Demo  ",
        customer_key=" acme ",
        display_name=" ACME Demo ",
        metadata=metadata,
    )
    metadata["labels"].append("mutated")

    assert record.recipe_key == "acme-demo"
    assert record.customer_key == "acme"
    assert record.display_name == "ACME Demo"
    assert record.status == "draft"
    assert record.latest_version_number == 0
    assert record.metadata_json == {"labels": ["draft"], "analysis": {"source": "repo"}}
    assert session.added == [record]
    assert session.flush_calls == 1


@pytest.mark.asyncio
async def test_repository_rejects_unknown_status() -> None:
    session = _FakeSession()
    repo = CustomerDemoRecipeRepository(session)

    with pytest.raises(ValueError, match="Unknown customer demo recipe status"):
        await repo.create_draft(
            organization_id=uuid4(),
            recipe_key="acme",
            customer_key="acme",
            display_name="ACME Demo",
            status="launchable",
        )

    assert session.added == []
    assert session.flush_calls == 0


@pytest.mark.asyncio
async def test_repository_create_version_increments_and_copies_snapshot() -> None:
    session = _FakeSession(latest_version_number=2)
    repo = CustomerDemoRecipeRepository(session)
    record = CustomerDemoRecipeRecord(
        id=uuid4(),
        organization_id=uuid4(),
        recipe_key="acme",
        customer_key="acme",
        display_name="ACME Demo",
        status="draft",
        latest_version_number=2,
        metadata_json={},
    )
    recipe = {"id": "acme", "repositories": [{"name": "web"}]}

    version = await repo.create_version(
        record,
        recipe=recipe,
        metadata={"source": "analysis"},
        source="repo_index",
        change_summary="Initial indexed draft",
        created_by_user_id=uuid4(),
    )
    recipe["repositories"].append({"name": "backend"})

    assert isinstance(version, CustomerDemoRecipeVersion)
    assert version.version_number == 3
    assert version.recipe_record_id == record.id
    assert version.organization_id == record.organization_id
    assert version.recipe_json == {"id": "acme", "repositories": [{"name": "web"}]}
    assert version.metadata_json == {"source": "analysis"}
    assert record.latest_version_number == 3
    assert session.added == [version]


class _ServiceRecipePayload(BaseModel):
    recipe_id: str
    details: dict[str, Any]


class _FakeCustomerRecipeRepo:
    def __init__(self, record: CustomerDemoRecipeRecord) -> None:
        self.record = record
        self.created_versions: list[CustomerDemoRecipeVersion] = []

    async def get_by_key_for_org(self, *, organization_id, recipe_key):  # noqa: ANN001
        return self.record if recipe_key == self.record.recipe_key else None

    async def create_draft(self, **_kwargs):  # noqa: ANN003
        raise AssertionError("save_draft should update the existing draft in this test")

    async def update_draft_metadata(self, record, **kwargs):  # noqa: ANN001, ANN003
        record.customer_key = kwargs["customer_key"]
        record.display_name = kwargs["display_name"]
        record.status = kwargs["status"]
        record.metadata_json = kwargs["metadata"]
        return record

    async def create_version(self, record, **kwargs):  # noqa: ANN001, ANN003
        version = CustomerDemoRecipeVersion(
            id=uuid4(),
            recipe_record_id=record.id,
            organization_id=record.organization_id,
            created_by_user_id=kwargs["created_by_user_id"],
            version_number=record.latest_version_number + 1,
            recipe_json=kwargs["recipe"],
            metadata_json=kwargs["metadata"] or {},
            source=kwargs["source"],
            change_summary=kwargs["change_summary"],
        )
        record.latest_version_number = version.version_number
        self.created_versions.append(version)
        return version


@pytest.mark.asyncio
async def test_service_save_draft_updates_metadata_and_versions_model_payload() -> None:
    record = CustomerDemoRecipeRecord(
        id=uuid4(),
        organization_id=uuid4(),
        recipe_key="acme",
        customer_key="acme",
        display_name="ACME Demo",
        status="draft",
        latest_version_number=1,
        metadata_json={},
    )
    fake_repo = _FakeCustomerRecipeRepo(record)
    service = CustomerDemoRecipePersistenceService(repository_factory=lambda _session: fake_repo)

    payload = _ServiceRecipePayload(recipe_id="acme", details={"routes": ["/"]})
    result = await service.save_draft(
        organization_id=record.organization_id,
        recipe_key="acme",
        customer_key="acme-enterprise",
        display_name="ACME Enterprise Demo",
        status="pending_review",
        metadata={"owner": "solutions"},
        recipe=payload,
        version_metadata={"analysis_id": "idx-1"},
        source="repo_index",
        change_summary="Captured first repo-indexed draft",
        updated_by_user_id=uuid4(),
        session=SimpleNamespace(),
    )

    assert result.record is record
    assert result.version is fake_repo.created_versions[0]
    assert record.customer_key == "acme-enterprise"
    assert record.display_name == "ACME Enterprise Demo"
    assert record.status == "pending_review"
    assert record.metadata_json == {"owner": "solutions"}
    assert result.version.recipe_json == {
        "recipe_id": "acme",
        "details": {"routes": ["/"]},
    }
    assert result.version.version_number == 2


def test_customer_recipe_draft_schema_strips_text_and_rejects_empty_required_fields() -> None:
    request = CustomerDemoRecipeDraftCreateRequest(
        organization_id=" org-1 ",
        recipe_key=" acme ",
        customer_key=" acme-customer ",
        display_name=" ACME Demo ",
        source=" ",
        change_summary=" initial draft ",
    )

    assert request.organization_id == "org-1"
    assert request.recipe_key == "acme"
    assert request.customer_key == "acme-customer"
    assert request.display_name == "ACME Demo"
    assert request.source is None
    assert request.change_summary == "initial draft"

    with pytest.raises(ValidationError):
        CustomerDemoRecipeDraftCreateRequest(
            organization_id="org-1",
            recipe_key=" ",
            customer_key="acme",
            display_name="ACME Demo",
        )
