"""Tests for KnowledgeAssetService behavior."""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Optional

import pytest

import knowledge.service as svc_mod
from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
from knowledge.service import KnowledgeAssetService

pytestmark = pytest.mark.unit

_ORG = uuid.uuid4()
_USER = uuid.uuid4()


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class _FakeAsset(SimpleNamespace):
    """Minimal stand-in for an ORM asset row."""
    pass


def _asset(**overrides):
    defaults = dict(
        id=uuid.uuid4(),
        organization_id=_ORG,
        documentation_source_id=None,
        asset_type="pdf",
        storage_path=None,
        url=None,
        url_type=None,
        processing_status="pending",
        title="t",
        filename="f.pdf",
        summary=None,
        processing_error=None,
        extracted_content=None,
        facets=None,
        processed_at=None,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        file_size_bytes=None,
        created_by_user_id=None,
    )
    defaults.update(overrides)
    return _FakeAsset(**defaults)


class _FakeRepo:
    def __init__(self, asset=None):
        self._asset = asset
        self.created = None
        self.updates = []
        self.deleted = []

    async def create_asset(self, **kw):
        self._asset = _asset(**kw)
        self.created = kw
        return self._asset

    async def get_by_id(self, aid):
        if self._asset and self._asset.id == aid:
            return self._asset
        return None

    async def update_asset(self, aid, **kw):
        self.updates.append(kw)
        if self._asset:
            for k, v in kw.items():
                setattr(self._asset, k, v)
        return self._asset

    async def delete_asset(self, aid):
        self.deleted.append(aid)
        return True


class _FakeStorage:
    def __init__(self, *, fail_delete=False):
        self._fail_delete = fail_delete
        self.deleted = []

    def get_file_info(self, path):
        return {"size": 1024}

    def download_file(self, path):
        return b"%PDF-1.4 fake"

    def get_public_url(self, path):
        return f"https://storage.example.com/{path}"

    async def delete_file(self, path):
        if self._fail_delete:
            raise RuntimeError("storage unavailable")
        self.deleted.append(path)


class _FakeSession:
    async def commit(self):
        pass

    async def rollback(self):
        pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_service(repo=None, storage=None):
    session = _FakeSession()
    # Bypass AsyncSession type check in the repository constructor.
    _orig_init = KnowledgeAssetRepository.__init__
    KnowledgeAssetRepository.__init__ = lambda self, s: setattr(self, '_session', s)
    try:
        service = KnowledgeAssetService(db_session=session, storage=storage or _FakeStorage())
    finally:
        KnowledgeAssetRepository.__init__ = _orig_init
    if repo:
        service.repository = repo
    return service


# ---------------------------------------------------------------------------
# Tests — upload_and_process_file
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_upload_pdf_success(monkeypatch):
    repo = _FakeRepo()
    service = _build_service(repo=repo, storage=_FakeStorage())

    class _FakePdfExtractor:
        async def extract_pdf_content(self, pdf_bytes, filename):
            return {"extracted_content": {"summary": "hello"}, "facets": {"lang": "en"}}

    monkeypatch.setattr(svc_mod, "PdfContentExtractor", _FakePdfExtractor)

    asset = await service.upload_and_process_file(
        organization_id=_ORG, user_id=_USER,
        storage_path="ka/org/file.pdf", filename="file.pdf", file_type="pdf",
    )

    assert asset.processing_status == "completed"
    assert asset.extracted_content["summary"] == "hello"


@pytest.mark.asyncio
async def test_upload_video_success(monkeypatch):
    repo = _FakeRepo()
    service = _build_service(repo=repo, storage=_FakeStorage())

    class _FakeVideoProcessor:
        async def process_video(self, *, video_url, video_storage_path):
            return {
                "status": "completed",
                "completeness_score": 0.9,
                "facets": {"summary": "video summary", "document_type": "demo"},
            }

    monkeypatch.setattr(svc_mod, "OnboardingVideoProcessor", _FakeVideoProcessor)

    asset = await service.upload_and_process_file(
        organization_id=_ORG, user_id=_USER,
        storage_path="ka/org/vid.mp4", filename="vid.mp4", file_type="video",
    )

    assert asset.processing_status == "completed"
    assert asset.extracted_content["source_type"] == "video"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("file_type", "filename"),
    [
        ("markdown", "notes.md"),
        ("text", "notes.txt"),
    ],
)
async def test_upload_text_based_asset_success(monkeypatch, file_type, filename):
    repo = _FakeRepo()
    service = _build_service(repo=repo, storage=_FakeStorage())

    class _FakeTextExtractor:
        async def extract_text_content(self, file_bytes, filename, source_type):
            return {
                "extracted_content": {
                    "summary": "text summary",
                    "source_type": source_type,
                    "text": "plain content",
                },
                "facets": {"features": [{"name": "Docs"}]},
            }

    monkeypatch.setattr(svc_mod, "TextContentExtractor", _FakeTextExtractor)

    asset = await service.upload_and_process_file(
        organization_id=_ORG, user_id=_USER,
        storage_path=f"ka/org/{filename}", filename=filename, file_type=file_type,
    )

    assert asset.processing_status == "completed"
    assert asset.extracted_content["source_type"] == file_type
    assert asset.summary == "text summary"


@pytest.mark.asyncio
async def test_upload_unsupported_type_raises(monkeypatch):
    repo = _FakeRepo()
    service = _build_service(repo=repo)

    with pytest.raises(ValueError, match="Unsupported file type"):
        await service.upload_and_process_file(
            organization_id=_ORG, user_id=_USER,
            storage_path="ka/org/doc.docx", filename="doc.docx", file_type="docx",
        )

    assert repo.updates[-1].get("processing_status") == "failed"


# ---------------------------------------------------------------------------
# Tests — add_url_asset
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_add_url_success(monkeypatch):
    repo = _FakeRepo()
    service = _build_service(repo=repo)

    class _FakeUrlExtractor:
        async def extract_url_content(self, url):
            return {"extracted_content": {"title": "Page", "description": "desc"}, "facets": {}}

    monkeypatch.setattr(svc_mod, "UrlContentExtractor", _FakeUrlExtractor)

    asset = await service.add_url_asset(
        organization_id=_ORG, user_id=_USER, url="https://example.com",
    )

    assert asset.processing_status == "completed"
    assert asset.summary is not None


@pytest.mark.asyncio
async def test_add_url_failure_marks_failed(monkeypatch):
    repo = _FakeRepo()
    service = _build_service(repo=repo)

    class _FailingUrlExtractor:
        async def extract_url_content(self, url):
            raise RuntimeError("network error")

    monkeypatch.setattr(svc_mod, "UrlContentExtractor", _FailingUrlExtractor)

    with pytest.raises(RuntimeError, match="network error"):
        await service.add_url_asset(
            organization_id=_ORG, user_id=_USER, url="https://fail.example.com",
        )

    assert repo.updates[-1].get("processing_status") == "failed"
    assert "network error" in repo.updates[-1].get("processing_error", "")


@pytest.mark.asyncio
async def test_add_documentation_url_asset_links_source_id():
    repo = _FakeRepo()
    service = _build_service(repo=repo)
    docs_source_id = uuid.uuid4()

    asset = await service.add_documentation_url_asset(
        organization_id=_ORG,
        user_id=_USER,
        url="https://docs.example.com",
        documentation_source_id=docs_source_id,
    )

    assert asset.processing_status == "processing"
    assert asset.documentation_source_id == docs_source_id
    assert repo.created["documentation_source_id"] == docs_source_id


# ---------------------------------------------------------------------------
# Tests — refresh_url_asset
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_refresh_nonexistent_raises():
    repo = _FakeRepo()  # no asset
    service = _build_service(repo=repo)

    with pytest.raises(ValueError, match="not found"):
        await service.refresh_url_asset(uuid.uuid4())


@pytest.mark.asyncio
async def test_refresh_non_url_raises():
    existing = _asset(asset_type="pdf", url=None)
    repo = _FakeRepo(asset=existing)
    service = _build_service(repo=repo)

    with pytest.raises(ValueError, match="URL assets"):
        await service.refresh_url_asset(existing.id)


# ---------------------------------------------------------------------------
# Tests — delete_asset
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_delete_with_storage_file():
    existing = _asset(storage_path="ka/org/file.pdf")
    repo = _FakeRepo(asset=existing)
    storage = _FakeStorage()
    service = _build_service(repo=repo, storage=storage)

    result = await service.delete_asset(existing.id)

    assert result is True
    assert existing.storage_path in storage.deleted
    assert existing.id in repo.deleted


@pytest.mark.asyncio
async def test_delete_url_only_no_storage():
    existing = _asset(asset_type="url", storage_path=None)
    repo = _FakeRepo(asset=existing)
    storage = _FakeStorage()
    service = _build_service(repo=repo, storage=storage)

    result = await service.delete_asset(existing.id)

    assert result is True
    assert len(storage.deleted) == 0
    assert existing.id in repo.deleted


@pytest.mark.asyncio
async def test_delete_storage_failure_raises():
    existing = _asset(storage_path="ka/org/file.pdf")
    repo = _FakeRepo(asset=existing)
    storage = _FakeStorage(fail_delete=True)
    service = _build_service(repo=repo, storage=storage)

    with pytest.raises(RuntimeError, match="storage unavailable"):
        await service.delete_asset(existing.id)

    # DB row should NOT have been deleted
    assert len(repo.deleted) == 0
