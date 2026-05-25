from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from onboarding.services.interviewer_service import InterviewerService


pytestmark = pytest.mark.unit


class _FakeRepository:
    def __init__(self, interviewer):
        self.interviewer = interviewer
        self.updates = []
        self.created = []

    async def get_primary_interviewer_by_organization(self, organization_id):
        return None

    async def get_interviewer_by_id(self, interviewer_id, include_sessions: bool = False):
        return self.interviewer

    async def create_interviewer(self, **kwargs):
        self.created.append(kwargs)
        interviewer = SimpleNamespace(
            id=uuid.uuid4(),
            organization_id=kwargs["organization_id"],
            created_by_user_id=kwargs["created_by_user_id"],
            token=kwargs["token"],
            website_url=kwargs.get("website_url"),
            knowledge_base_url=kwargs.get("knowledge_base_url"),
            selected_video_ids=kwargs.get("selected_video_ids", []),
            knowledge_asset_ids=[],
            name=kwargs.get("name"),
            is_primary=kwargs.get("is_primary", False),
            processing_status="pending",
            processing_error=None,
            created_at=None,
            updated_at=None,
        )
        self.interviewer = interviewer
        return interviewer

    async def update_interviewer(self, interviewer_id, **kwargs):
        self.updates.append(kwargs)
        for key, value in kwargs.items():
            setattr(self.interviewer, key, value)
        return self.interviewer

    async def get_sessions_by_interviewer(self, interviewer_id, limit=50):
        return []


class _FakeSession:
    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


class _FakeAssetRepository:
    def __init__(self, *_args, **_kwargs):
        self.created_assets = []

    async def get_by_url(self, organization_id, url):
        return None

    async def get_by_storage_path(self, organization_id, storage_path):
        return None

    async def create_asset(self, **kwargs):
        asset = SimpleNamespace(id=uuid.uuid4(), **kwargs)
        self.created_assets.append(asset)
        return asset

    async def update_asset(self, asset_id, **kwargs):
        return SimpleNamespace(id=asset_id, **kwargs)

    async def get_by_ids(self, asset_ids, organization_id):
        return [
            SimpleNamespace(
                id=asset_id,
                asset_type="pdf",
                title=f"Asset {asset_id}",
                filename=f"{asset_id}.pdf",
                url=None,
            )
            for asset_id in asset_ids
        ]


@pytest.mark.asyncio
async def test_ingest_new_knowledge_uses_existing_confidence_and_updates_interviewer(monkeypatch):
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        website_url="https://example.com",
        knowledge_base_url=None,
        selected_video_ids=[],
        knowledge_asset_ids=[uuid.uuid4()],
        name="Acme",
        knowledge_profile=SimpleNamespace(
            confidence_by_area={"product_description": 0.91},
        ),
        processing_status="completed",
        processing_error=None,
        facets={"product": {"name": "Acme"}},
        synthesis={"confidence_assessment": {}},
        interview_rubric={},
        extracted_content={},
        video_overview=None,
    )
    fake_session = _FakeSession()
    fake_repo = _FakeRepository(interviewer)

    service = InterviewerService.__new__(InterviewerService)
    service.db_session = fake_session
    service.repository = fake_repo
    service.url_extractor = None
    service.planner = None
    service._storage = None

    async def _validate_selected_video_ids(*, organization_id, selected_video_ids):
        return list(selected_video_ids or [])

    async def _process_sources(*args, **kwargs):
        captured["process_args"] = args
        captured["process_kwargs"] = kwargs
        return (
            {"knowledge_asset_0": {"summary": "new doc"}},
            {"product": {"name": "Acme"}, "features": [{"name": "Docs"}]},
            {},
        )

    async def _run_synthesis(*args, **kwargs):
        return {"confidence_assessment": {"unknown": ["pricing"]}}

    captured = {}

    def _generate_rubric_from_facets(*args, **kwargs):
        captured["existing_confidence"] = kwargs.get("existing_confidence")
        return {"topics": [], "initial_confidence": kwargs.get("existing_confidence", {})}

    class _FakeProfileService:
        def __init__(self, db_session):
            self.db_session = db_session

        async def seed_from_interviewer(self, interviewer_id, **kwargs):
            captured["seed_kwargs"] = kwargs
            return None, None

    monkeypatch.setattr(service, "_validate_selected_video_ids", _validate_selected_video_ids)
    monkeypatch.setattr(service, "_process_sources", _process_sources)
    monkeypatch.setattr(service, "_run_synthesis", _run_synthesis)
    monkeypatch.setattr(service, "_generate_rubric_from_facets", _generate_rubric_from_facets)
    monkeypatch.setattr(
        "onboarding.services.interviewer_service.KnowledgeProfileService",
        _FakeProfileService,
    )

    result = await service.ingest_new_knowledge(
        interviewer.id,
        user_id=uuid.uuid4(),
        knowledge_asset_ids=[uuid.uuid4()],
    )

    assert result.processing_status == "completed"
    assert captured["existing_confidence"] == {"product_description": 0.91}
    assert "seed_kwargs" in captured
    assert captured["process_args"][0] is None
    assert captured["process_args"][1] is None
    assert len(captured["process_kwargs"]["knowledge_asset_ids"]) == 1
    assert fake_repo.updates[0]["processing_status"] == "processing"
    assert fake_repo.updates[-1]["processing_status"] == "completed"


@pytest.mark.asyncio
async def test_create_interviewer_reuses_primary_training_workspace(monkeypatch):
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        website_url="https://existing.example.com",
        knowledge_base_url=None,
        selected_video_ids=[],
        knowledge_asset_ids=[],
        name="Primary Training",
        is_primary=True,
    )

    class _PrimaryRepository(_FakeRepository):
        async def get_primary_interviewer_by_organization(self, organization_id):
            return interviewer

    fake_session = _FakeSession()
    fake_repo = _PrimaryRepository(interviewer)

    service = InterviewerService.__new__(InterviewerService)
    service.db_session = fake_session
    service.repository = fake_repo
    service.url_extractor = None
    service.planner = None
    service._storage = None

    captured = {}

    async def _ingest_new_knowledge(
        interviewer_id,
        **kwargs,
    ):
        captured["interviewer_id"] = interviewer_id
        captured["kwargs"] = kwargs
        return interviewer

    monkeypatch.setattr(service, "ingest_new_knowledge", _ingest_new_knowledge)

    result = await service.create_interviewer(
        organization_id=interviewer.organization_id,
        user_id=uuid.uuid4(),
        website_url="https://docs.example.com",
        knowledge_base_url="https://kb.example.com",
        knowledge_asset_ids=[uuid.uuid4()],
    )

    assert result is interviewer
    assert captured["interviewer_id"] == interviewer.id
    assert captured["kwargs"]["trigger_type"] == "asset_attach"
    assert getattr(result, "reused_existing") is True


@pytest.mark.asyncio
async def test_start_create_interviewer_job_returns_processing_primary_and_schedules_work(monkeypatch):
    fake_session = _FakeSession()
    fake_repo = _FakeRepository(None)

    service = InterviewerService.__new__(InterviewerService)
    service.db_session = fake_session
    service.repository = fake_repo
    service.url_extractor = None
    service.planner = None
    service._storage = None

    captured = {}

    async def _validate_selected_video_ids(*, organization_id, selected_video_ids):
        return list(selected_video_ids or [])

    async def _generate_unique_token():
        return "test-token"

    def _schedule_background_job(coro):
        captured["scheduled"] = coro
        coro.close()

    monkeypatch.setattr(service, "_validate_selected_video_ids", _validate_selected_video_ids)
    monkeypatch.setattr(service, "_generate_unique_token", _generate_unique_token)
    monkeypatch.setattr(service, "_schedule_background_job", _schedule_background_job)

    interviewer = await service.start_create_interviewer_job(
        organization_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        website_url="https://example.com",
    )

    assert interviewer.processing_status == "processing"
    assert interviewer.is_primary is True
    assert getattr(interviewer, "reused_existing") is False
    assert "scheduled" in captured


@pytest.mark.asyncio
async def test_start_ingest_new_knowledge_job_returns_processing_and_schedules_work(monkeypatch):
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        processing_status="completed",
        processing_error=None,
    )
    fake_session = _FakeSession()
    fake_repo = _FakeRepository(interviewer)

    service = InterviewerService.__new__(InterviewerService)
    service.db_session = fake_session
    service.repository = fake_repo
    service.url_extractor = None
    service.planner = None
    service._storage = None

    captured = {}

    def _schedule_background_job(coro):
        captured["scheduled"] = coro
        coro.close()

    monkeypatch.setattr(service, "_schedule_background_job", _schedule_background_job)

    result = await service.start_ingest_new_knowledge_job(
        interviewer.id,
        user_id=uuid.uuid4(),
        knowledge_asset_ids=[uuid.uuid4()],
    )

    assert result.processing_status == "processing"
    assert fake_repo.updates[-1]["processing_status"] == "processing"
    assert "scheduled" in captured


@pytest.mark.asyncio
async def test_consolidate_interviewers_archives_legacy_records(monkeypatch):
    target = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        website_url="https://primary.example.com",
        knowledge_base_url=None,
        selected_video_ids=[],
        knowledge_asset_ids=[],
        is_primary=True,
        is_active=True,
    )
    legacy = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=target.organization_id,
        website_url="https://legacy.example.com",
        knowledge_base_url=None,
        selected_video_ids=[],
        knowledge_asset_ids=[],
        is_primary=False,
        is_active=True,
    )

    class _ConsolidationRepository(_FakeRepository):
        def __init__(self, target_interviewer, legacy_interviewer):
            super().__init__(target_interviewer)
            self.target = target_interviewer
            self.legacy = legacy_interviewer

        async def get_interviewer_by_id(self, interviewer_id, include_sessions: bool = False):
            if interviewer_id == self.target.id:
                return self.target
            if interviewer_id == self.legacy.id:
                return self.legacy
            return None

        async def update_interviewer(self, interviewer_id, **kwargs):
            interviewer = await self.get_interviewer_by_id(interviewer_id)
            self.updates.append((interviewer_id, kwargs))
            for key, value in kwargs.items():
                setattr(interviewer, key, value)
            return interviewer

        async def get_sessions_by_interviewer(self, interviewer_id, limit=50):
            if interviewer_id == self.legacy.id:
                return [SimpleNamespace(id=uuid.uuid4(), phase="completed", created_at=1)]
            return []

    fake_session = _FakeSession()
    fake_repo = _ConsolidationRepository(target, legacy)

    service = InterviewerService.__new__(InterviewerService)
    service.db_session = fake_session
    service.repository = fake_repo
    service.url_extractor = None
    service.planner = None
    service._storage = None

    captured = {}

    async def _ingest_new_knowledge(*, interviewer_id, **kwargs):
        captured["ingest_interviewer_id"] = interviewer_id
        captured["ingest_kwargs"] = kwargs
        return target

    class _FakeBatchRepo:
        def __init__(self, db_session):
            self.db_session = db_session

        async def list_by_interviewer(self, interviewer_id, limit=1):
            return [SimpleNamespace(id=uuid.uuid4())]

    class _FakeProfileService:
        def __init__(self, db_session):
            self.db_session = db_session

        async def merge_session_into_interviewer_profile(self, session_id, **kwargs):
            captured.setdefault("merged_sessions", []).append((session_id, kwargs))
            return None

    monkeypatch.setattr(service, "ingest_new_knowledge", _ingest_new_knowledge)
    monkeypatch.setattr(
        "onboarding.services.interviewer_service.InterviewerIngestionBatchRepository",
        _FakeBatchRepo,
    )
    monkeypatch.setattr(
        "onboarding.services.interviewer_service.KnowledgeProfileService",
        _FakeProfileService,
    )

    result = await service.consolidate_interviewers(
        target_interviewer_id=target.id,
        source_interviewer_ids=[legacy.id],
        user_id=uuid.uuid4(),
    )

    assert result is target
    assert captured["ingest_interviewer_id"] == target.id
    assert captured["ingest_kwargs"]["trigger_type"] == "consolidation"
    assert legacy.is_active is False
    assert target.is_primary is True
    assert len(captured["merged_sessions"]) == 1


@pytest.mark.asyncio
async def test_process_sources_keeps_temp_upload_when_promotion_fails(monkeypatch):
    service = InterviewerService.__new__(InterviewerService)
    service.db_session = _FakeSession()
    service.repository = _FakeRepository(None)
    service.url_extractor = None
    service.planner = None
    service._storage = None

    deleted_paths = []

    async def _promote_uploaded_file(**_kwargs):
        raise ValueError("storage error")

    async def _delete_temp_upload(storage_path):
        deleted_paths.append(storage_path)

    async def _find_or_create_org_asset(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        "onboarding.services.interviewer_service.KnowledgeAssetRepository",
        _FakeAssetRepository,
    )
    monkeypatch.setattr(service, "_promote_uploaded_file", _promote_uploaded_file)
    monkeypatch.setattr(service, "_delete_temp_upload", _delete_temp_upload)
    monkeypatch.setattr(service, "_find_or_create_org_asset", _find_or_create_org_asset)

    all_content, all_facets, demo_video_facets = await service._process_sources(
        website_url=None,
        knowledge_base_url=None,
        file_uploads=[
            {
                "file_type": "pdf",
                "storage_path": "temp/uploads/file.pdf",
                "filename": "file.pdf",
            }
        ],
        interviewer_id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
    )

    assert deleted_paths == []
    assert "pdf_0_error" in all_content
    assert all_facets == {}
    assert demo_video_facets == {}


@pytest.mark.asyncio
async def test_preview_knowledge_removal_reports_risk_and_reopened_questions(monkeypatch):
    asset_id = uuid.uuid4()
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        website_url="https://example.com",
        knowledge_base_url=None,
        selected_video_ids=[],
        knowledge_asset_ids=[asset_id],
        facets={
            "pricing": {
                "summary": "Pricing starts at $99.",
                "_source": "knowledge: Pricing Deck",
            }
        },
        knowledge_profile=SimpleNamespace(
            version=3,
            confidence_by_area={"pricing": 0.9},
            open_questions=[],
            knowledge_profile={
                "confirmed_topic_summaries": {
                    "pricing": {
                        "topic_name": "Pricing",
                        "summary": "Pricing starts at $99.",
                    }
                }
            },
        ),
    )
    service = InterviewerService.__new__(InterviewerService)
    service.db_session = _FakeSession()
    service.repository = _FakeRepository(interviewer)
    service.url_extractor = None
    service.planner = None
    service._storage = None

    class _PreviewAssetRepo(_FakeAssetRepository):
        async def get_by_ids(self, asset_ids, organization_id):
            return [
                SimpleNamespace(
                    id=asset_id,
                    asset_type="pdf",
                    title="Pricing Deck",
                    filename="pricing.pdf",
                    url=None,
                )
                for asset_id in asset_ids
            ]

    monkeypatch.setattr(
        "onboarding.services.interviewer_service.KnowledgeAssetRepository",
        _PreviewAssetRepo,
    )

    preview = await service.preview_knowledge_removal(
        interviewer.id,
        knowledge_asset_ids=[asset_id],
    )

    assert preview["removed_sources"]
    assert preview["knowledge_at_risk"][0]["topic_id"] == "pricing"
    assert preview["knowledge_at_risk"][0]["change_type"] == "changed"
    assert any(question["topic_id"] == "pricing" for question in preview["reopened_questions"])
    assert preview["prompt_impact"]["impact_level"] == "required"


@pytest.mark.asyncio
async def test_remove_knowledge_sources_rebuilds_from_remaining_sources(monkeypatch):
    kept_asset_id = uuid.uuid4()
    removed_asset_id = uuid.uuid4()
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        website_url="https://example.com",
        knowledge_base_url="https://docs.example.com",
        selected_video_ids=[],
        knowledge_asset_ids=[kept_asset_id, removed_asset_id],
        processing_status="completed",
        processing_error=None,
    )
    service = InterviewerService.__new__(InterviewerService)
    service.db_session = _FakeSession()
    service.repository = _FakeRepository(interviewer)
    service.url_extractor = None
    service.planner = None
    service._storage = None

    captured = {}

    class _RemovalAssetRepo(_FakeAssetRepository):
        async def get_by_ids(self, asset_ids, organization_id):
            items = []
            for asset_id in asset_ids:
                items.append(
                    SimpleNamespace(
                        id=asset_id,
                        asset_type="pdf",
                        title=f"Asset {asset_id}",
                        filename=f"{asset_id}.pdf",
                        url=None,
                    )
                )
            return items

    async def _ingest_new_knowledge(interviewer_id, **kwargs):
        captured["ingest_interviewer_id"] = interviewer_id
        captured["ingest_kwargs"] = kwargs
        return interviewer

    class _FakeProfileService:
        def __init__(self, db_session):
            self.db_session = db_session

        async def rebuild_profile_from_history(self, interviewer_id, **kwargs):
            captured["rebuild"] = {"interviewer_id": interviewer_id, "kwargs": kwargs}
            return None, None

    monkeypatch.setattr(
        "onboarding.services.interviewer_service.KnowledgeAssetRepository",
        _RemovalAssetRepo,
    )
    monkeypatch.setattr(
        "onboarding.services.interviewer_service.KnowledgeProfileService",
        _FakeProfileService,
    )
    monkeypatch.setattr(service, "ingest_new_knowledge", _ingest_new_knowledge)

    result = await service.remove_knowledge_sources(
        interviewer.id,
        user_id=uuid.uuid4(),
        remove_knowledge_base=True,
        knowledge_asset_ids=[removed_asset_id],
    )

    assert result is interviewer
    assert captured["ingest_interviewer_id"] == interviewer.id
    assert captured["ingest_kwargs"]["replace_existing_sources"] is True
    assert captured["ingest_kwargs"]["trigger_type"] == "source_removal"
    assert captured["ingest_kwargs"]["knowledge_asset_ids"] == [kept_asset_id]
    assert captured["ingest_kwargs"]["knowledge_base_url"] is None
    assert captured["rebuild"]["interviewer_id"] == interviewer.id
    assert captured["rebuild"]["kwargs"]["trigger_type"] == "source_removal"


@pytest.mark.asyncio
async def test_process_sources_reingest_refreshes_docs_assets_via_source_sync(monkeypatch):
    asset_id = uuid.uuid4()
    source_id = uuid.uuid4()
    captured = {"docs_sync": []}

    class _SessionWithExpire(_FakeSession):
        def expire_all(self):
            captured["expired"] = True

    service = InterviewerService.__new__(InterviewerService)
    service.db_session = _SessionWithExpire()
    service.repository = _FakeRepository(None)
    service.url_extractor = None
    service.planner = None
    service._storage = object()

    docs_asset = SimpleNamespace(
        id=asset_id,
        asset_type="url",
        url="https://docs.example.com/core/introduction",
        url_type="documentation",
        documentation_source_id=source_id,
        processing_status="completed",
        extracted_content={
            "summary": "Overview",
            "document_type": "support_docs",
            "topic_summaries": [
                {
                    "topic_id": "core",
                    "topic_name": "Core",
                    "summary": "Core docs topic",
                    "representative_paths": ["getting-started"],
                    "page_count": 3,
                }
            ],
        },
        facets={"features": [{"name": "Docs"}]},
        title="Docs",
        filename=None,
    )

    class _DocsAssetRepo(_FakeAssetRepository):
        async def get_by_ids(self, asset_ids, organization_id):
            return [docs_asset]

        async def get_by_id(self, asset_id):
            return docs_asset

    async def _fake_docs_sync(documentation_source_id, **kwargs):
        captured["docs_sync"].append((documentation_source_id, kwargs))

    class _UnexpectedKnowledgeAssetService:
        def __init__(self, *args, **kwargs):
            pass

        async def refresh_asset(self, *args, **kwargs):
            raise AssertionError("generic knowledge-asset refresh should not run for documentation assets")

    monkeypatch.setattr(
        "onboarding.services.interviewer_service.KnowledgeAssetRepository",
        _DocsAssetRepo,
    )
    monkeypatch.setattr(
        "onboarding.services.interviewer_service.crawl_and_sync_documentation_source",
        _fake_docs_sync,
    )
    monkeypatch.setattr(
        "onboarding.services.interviewer_service.KnowledgeAssetService",
        _UnexpectedKnowledgeAssetService,
    )

    all_content, all_facets, demo_video_facets = await service._process_sources(
        website_url=None,
        knowledge_base_url=None,
        knowledge_asset_ids=[asset_id],
        refresh_asset_files=True,
        organization_id=uuid.uuid4(),
        persist_org_assets=False,
    )

    assert captured["docs_sync"] == [(source_id, {"target_asset_ids": [asset_id]})]
    assert captured["expired"] is True
    assert f"knowledge_asset_{asset_id}_overview" in all_content
    assert all_facets["features"][0]["name"] == "Docs"
    assert demo_video_facets == {}
