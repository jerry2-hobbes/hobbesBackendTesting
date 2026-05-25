import base64
import io

import pytest
from PIL import Image
from starlette.datastructures import UploadFile

from services import temporary_attachment_context_service as svc_module
from services.temporary_attachment_context_service import TemporaryAttachmentContextService


def _upload(name: str, content_type: str, data: bytes) -> UploadFile:
    return UploadFile(filename=name, file=io.BytesIO(data), headers={"content-type": content_type})


def _png_bytes() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (16, 16), color="white").save(out, format="PNG")
    return out.getvalue()


@pytest.mark.asyncio
async def test_text_attachment_is_normalized_without_storage():
    bundle = await TemporaryAttachmentContextService().build_bundle([
        _upload("notes.txt", "text/plain", b"hello\r\nworld"),
    ])

    try:
        assert bundle.images == []
        assert len(bundle.text_context_items) == 1
        assert bundle.text_context_items[0].text == "hello\nworld"
        assert "notes.txt" not in bundle.text_context()
    finally:
        await bundle.release_capacity()


@pytest.mark.asyncio
async def test_image_attachment_becomes_bounded_base64_context():
    bundle = await TemporaryAttachmentContextService().build_bundle([
        _upload("screen.png", "image/png", _png_bytes()),
    ])

    try:
        assert len(bundle.images) == 1
        image = bundle.images[0]
        assert image.media_type == "image/jpeg"
        assert image.source_kind == "image"
        assert image.base64_data
    finally:
        await bundle.release_capacity()


@pytest.mark.asyncio
async def test_rejects_more_than_three_files():
    with pytest.raises(Exception) as exc_info:
        await TemporaryAttachmentContextService().build_bundle([
            _upload("a.txt", "text/plain", b"a"),
            _upload("b.txt", "text/plain", b"b"),
            _upload("c.txt", "text/plain", b"c"),
            _upload("d.txt", "text/plain", b"d"),
        ])

    assert getattr(exc_info.value, "detail", {}).get("code") == "too_many_attachments"


@pytest.mark.asyncio
async def test_pdf_becomes_native_document_without_rasterizing(monkeypatch):
    monkeypatch.setattr(svc_module, "_pdfinfo_from_path", lambda _path: {"Pages": 2})

    raw = b"%PDF-1.7\n%test"
    bundle = await TemporaryAttachmentContextService().build_bundle([
        _upload("deck.pdf", "application/pdf", raw),
    ])

    try:
        assert bundle.images == []
        assert len(bundle.documents) == 1
        document = bundle.documents[0]
        assert document.media_type == "application/pdf"
        assert document.page_count == 2
        assert base64.b64decode(document.base64_data) == raw
        # Generic placeholder filename — never the user's real filename.
        assert document.filename == "attachment.pdf"
        assert bundle.text_context_items == []
    finally:
        await bundle.release_capacity()


@pytest.mark.asyncio
async def test_rejects_pdf_with_too_many_pages(monkeypatch):
    monkeypatch.setattr(
        svc_module, "_pdfinfo_from_path", lambda _path: {"Pages": svc_module.MAX_PDF_PAGES + 1}
    )

    with pytest.raises(Exception) as exc_info:
        await TemporaryAttachmentContextService().build_bundle([
            _upload("deck.pdf", "application/pdf", b"%PDF-1.7\n%test"),
        ])

    assert getattr(exc_info.value, "detail", {}).get("code") == "pdf_too_many_pages"
