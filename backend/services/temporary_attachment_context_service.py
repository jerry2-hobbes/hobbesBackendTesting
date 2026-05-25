"""Temporary attachment validation and normalization for live session context.

This service intentionally does not write to storage or the database. It turns
uploaded files into bounded in-memory context that callers must discard after
the current request/stream finishes.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Literal

from fastapi import HTTPException, UploadFile, status
from PIL import Image, UnidentifiedImageError

logger = logging.getLogger(__name__)


def _pdfinfo_from_path(path: str):
    from pdf2image import pdfinfo_from_path
    return pdfinfo_from_path(path)


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return max(1.0, float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def temporary_attachments_enabled() -> bool:
    return os.getenv("TEMP_ATTACHMENTS_ENABLED", "true").strip().lower() not in {"0", "false", "no", "off"}


MAX_FILES_PER_MESSAGE = _env_int("TEMP_ATTACHMENTS_MAX_FILES", 3)
MAX_TOTAL_BYTES = _env_int("TEMP_ATTACHMENTS_MAX_TOTAL_BYTES", 25 * 1024 * 1024)
MAX_IMAGE_BYTES = _env_int("TEMP_ATTACHMENTS_MAX_IMAGE_BYTES", 10 * 1024 * 1024)
MAX_IMAGE_PIXELS = _env_int("TEMP_ATTACHMENTS_MAX_IMAGE_PIXELS", 20_000_000)
MAX_IMAGE_EDGE = _env_int("TEMP_ATTACHMENTS_MAX_IMAGE_EDGE", 2048)
MAX_PDF_BYTES = _env_int("TEMP_ATTACHMENTS_MAX_PDF_BYTES", 15 * 1024 * 1024)
MAX_PDF_PAGES = _env_int("TEMP_ATTACHMENTS_MAX_PDF_PAGES", 30)
MAX_TEXT_BYTES = _env_int("TEMP_ATTACHMENTS_MAX_TEXT_BYTES", 1 * 1024 * 1024)
MAX_TEXT_CHARS_PER_FILE = _env_int("TEMP_ATTACHMENTS_MAX_TEXT_CHARS", 6000)
MAX_COMBINED_TEXT_CHARS = _env_int("TEMP_ATTACHMENTS_MAX_COMBINED_TEXT_CHARS", 15000)
PROCESSING_TIMEOUT_SECONDS = _env_float("TEMP_ATTACHMENTS_PROCESSING_TIMEOUT_SECONDS", 45.0)
MAX_CONCURRENT_REQUESTS = _env_int("TEMP_ATTACHMENTS_MAX_CONCURRENT_REQUESTS", 10)
MAX_IN_FLIGHT_BYTES = _env_int("TEMP_ATTACHMENTS_MAX_IN_FLIGHT_BYTES", 250 * 1024 * 1024)

SUPPORTED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp"}
SUPPORTED_TEXT_TYPES = {"text/plain", "text/markdown", "text/csv"}
SUPPORTED_TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".csv"}

_request_semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
_byte_budget_lock = asyncio.Lock()
_in_flight_bytes = 0


@dataclass
class TemporaryImageAttachment:
    media_type: Literal["image/png", "image/jpeg"]
    base64_data: str
    width: int
    height: int
    size_bytes: int
    source_kind: Literal["image", "pdf_page"]


@dataclass
class TemporaryTextAttachment:
    source_type: Literal["text", "markdown", "csv"]
    text: str
    size_bytes: int
    warnings: list[str] = field(default_factory=list)


@dataclass
class TemporaryPdfAttachment:
    base64_data: str
    size_bytes: int
    page_count: int
    media_type: Literal["application/pdf"] = "application/pdf"
    # Generic placeholder filename — never the user's real filename (can contain PII).
    filename: str = "attachment.pdf"
    warnings: list[str] = field(default_factory=list)


@dataclass
class TemporaryAttachmentBundle:
    images: list[TemporaryImageAttachment] = field(default_factory=list)
    documents: list[TemporaryPdfAttachment] = field(default_factory=list)
    text_context_items: list[TemporaryTextAttachment] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    total_bytes: int = 0
    _release_capacity: Callable[[], Awaitable[None]] | None = field(default=None, repr=False)

    async def release_capacity(self) -> None:
        if self._release_capacity is None:
            return
        release = self._release_capacity
        self._release_capacity = None
        await release()

    def text_context(self) -> str:
        if not self.text_context_items and not self.warnings:
            return ""

        parts: list[str] = []
        if self.warnings:
            parts.append("Warnings:\n" + "\n".join(f"- {warning}" for warning in self.warnings))

        remaining = MAX_COMBINED_TEXT_CHARS
        for idx, item in enumerate(self.text_context_items, start=1):
            if remaining <= 0:
                break
            text = item.text[:remaining]
            remaining -= len(text)
            parts.append(f"Attachment text context {idx} ({item.source_type}):\n{text}")

        return "\n\n".join(parts).strip()

    def has_context(self) -> bool:
        return bool(self.images or self.documents or self.text_context_items or self.warnings)


class TemporaryAttachmentError(HTTPException):
    def __init__(self, code: str, message: str, http_status: int = status.HTTP_422_UNPROCESSABLE_ENTITY):
        super().__init__(
            status_code=http_status,
            detail={"code": code, "message": message},
        )


class TemporaryAttachmentContextService:
    """Validate and normalize temporary uploads for one live request."""

    async def build_bundle(self, files: list[UploadFile]) -> TemporaryAttachmentBundle:
        if not files:
            return TemporaryAttachmentBundle()

        if not temporary_attachments_enabled():
            raise TemporaryAttachmentError(
                "temporary_attachments_disabled",
                "Temporary attachments are not enabled.",
                status.HTTP_404_NOT_FOUND,
            )

        if len(files) > MAX_FILES_PER_MESSAGE:
            raise TemporaryAttachmentError(
                "too_many_attachments",
                f"You can attach up to {MAX_FILES_PER_MESSAGE} files per message.",
            )

        await _request_semaphore.acquire()
        try:
            bundle = await asyncio.wait_for(
                self._build_bundle_inner(files),
                timeout=PROCESSING_TIMEOUT_SECONDS,
            )
            await self._reserve_byte_budget(bundle.total_bytes)
            byte_budget_reserved = bundle.total_bytes
            bundle._release_capacity = lambda: self._release_byte_budget(byte_budget_reserved)
            return bundle
        except asyncio.TimeoutError as exc:
            raise TemporaryAttachmentError(
                "attachment_processing_timeout",
                "Attachment processing timed out. Try fewer or smaller files.",
                status.HTTP_504_GATEWAY_TIMEOUT,
            ) from exc
        except TemporaryAttachmentError:
            raise
        except Exception as exc:
            logger.warning("Temporary attachment processing failed: %s", exc, exc_info=True)
            raise TemporaryAttachmentError(
                "attachment_processing_failed",
                "Attachments could not be processed. Try a smaller file or a different format.",
            ) from exc
        finally:
            _request_semaphore.release()

    async def _build_bundle_inner(self, files: list[UploadFile]) -> TemporaryAttachmentBundle:
        bundle = TemporaryAttachmentBundle()
        combined_text_chars = 0

        for file in files:
            content_type = self._normalize_content_type(file)
            suffix = Path(file.filename or "").suffix.lower()
            raw = await self._read_limited(file, content_type)
            bundle.total_bytes += len(raw)
            if bundle.total_bytes > MAX_TOTAL_BYTES:
                raise TemporaryAttachmentError(
                    "total_attachment_size_exceeded",
                    "The combined attachment size is too large.",
                    status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                )

            if content_type in SUPPORTED_IMAGE_TYPES:
                bundle.images.append(await self._process_image(raw, "image"))
            elif content_type == "application/pdf" or suffix == ".pdf":
                document = await self._process_pdf(raw)
                bundle.documents.append(document)
                bundle.warnings.extend(document.warnings)
            elif content_type in SUPPORTED_TEXT_TYPES or suffix in SUPPORTED_TEXT_SUFFIXES:
                item = self._process_text(raw, suffix, content_type)
                if combined_text_chars < MAX_COMBINED_TEXT_CHARS:
                    remaining = MAX_COMBINED_TEXT_CHARS - combined_text_chars
                    item.text = item.text[:remaining]
                    combined_text_chars += len(item.text)
                    bundle.text_context_items.append(item)
                else:
                    bundle.warnings.append("Some text attachments were truncated because the context limit was reached.")
            else:
                raise TemporaryAttachmentError(
                    "unsupported_attachment_type",
                    "Supported attachments are images, PDFs, text, markdown, and CSV files.",
                    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                )

        if not bundle.has_context():
            raise TemporaryAttachmentError("empty_attachment", "No usable attachment content was found.")

        return bundle

    @staticmethod
    def _normalize_content_type(file: UploadFile) -> str:
        return (file.content_type or "application/octet-stream").split(";")[0].strip().lower()

    async def _read_limited(self, file: UploadFile, content_type: str) -> bytes:
        limit = MAX_TEXT_BYTES
        if content_type in SUPPORTED_IMAGE_TYPES:
            limit = MAX_IMAGE_BYTES
        elif content_type == "application/pdf" or (file.filename or "").lower().endswith(".pdf"):
            limit = MAX_PDF_BYTES

        data = await file.read(limit + 1)
        await file.close()
        if not data:
            raise TemporaryAttachmentError("empty_attachment", "One of the attached files is empty.")
        if len(data) > limit:
            raise TemporaryAttachmentError(
                "attachment_too_large",
                "One of the attached files is too large.",
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
        return data

    async def _process_image(
        self,
        raw: bytes,
        source_kind: Literal["image", "pdf_page"],
    ) -> TemporaryImageAttachment:
        try:
            return await asyncio.to_thread(self._process_image_sync, raw, source_kind)
        except UnidentifiedImageError as exc:
            raise TemporaryAttachmentError("invalid_image", "One of the attached images is invalid.") from exc
        except Image.DecompressionBombError as exc:
            raise TemporaryAttachmentError("invalid_image", "One of the attached images is too large to process.") from exc

    @staticmethod
    def _process_image_sync(
        raw: bytes,
        source_kind: Literal["image", "pdf_page"],
    ) -> TemporaryImageAttachment:
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise TemporaryAttachmentError("invalid_image", "One of the attached images is too large to process.")

            image = image.convert("RGB")
            width, height = image.size
            longest_edge = max(width, height)
            if longest_edge > MAX_IMAGE_EDGE:
                scale = MAX_IMAGE_EDGE / float(longest_edge)
                new_size = (max(1, int(width * scale)), max(1, int(height * scale)))
                image = image.resize(new_size, Image.Resampling.LANCZOS)

            out = io.BytesIO()
            image.save(out, format="JPEG", quality=85, optimize=True)
            processed = out.getvalue()
            return TemporaryImageAttachment(
                media_type="image/jpeg",
                base64_data=base64.b64encode(processed).decode("ascii"),
                width=image.size[0],
                height=image.size[1],
                size_bytes=len(processed),
                source_kind=source_kind,
            )

    async def _process_pdf(self, raw: bytes) -> TemporaryPdfAttachment:
        if not raw.startswith(b"%PDF"):
            raise TemporaryAttachmentError("invalid_pdf", "One of the attached PDFs is invalid.")

        return await asyncio.to_thread(self._process_pdf_sync, raw)

    def _process_pdf_sync(self, raw: bytes) -> TemporaryPdfAttachment:
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                pdf_path = Path(temp_dir) / "attachment.pdf"
                pdf_path.write_bytes(raw)
                try:
                    info = _pdfinfo_from_path(str(pdf_path))
                    page_count = int(info.get("Pages") or 0)
                except Exception as exc:
                    raise TemporaryAttachmentError(
                        "pdf_processing_unavailable",
                        "PDF processing is unavailable. Please try an image or text file.",
                        status.HTTP_503_SERVICE_UNAVAILABLE,
                    ) from exc

                if page_count <= 0:
                    raise TemporaryAttachmentError("invalid_pdf", "One of the attached PDFs has no readable pages.")

                if page_count > MAX_PDF_PAGES:
                    raise TemporaryAttachmentError(
                        "pdf_too_many_pages",
                        f"This PDF has too many pages. Please attach a PDF with up to {MAX_PDF_PAGES} pages.",
                    )

                return TemporaryPdfAttachment(
                    base64_data=base64.b64encode(raw).decode("ascii"),
                    size_bytes=len(raw),
                    page_count=page_count,
                )
        except TemporaryAttachmentError:
            raise
        except Exception as exc:
            raise TemporaryAttachmentError("invalid_pdf", "One of the attached PDFs could not be processed.") from exc

    @staticmethod
    def _process_text(raw: bytes, suffix: str, content_type: str) -> TemporaryTextAttachment:
        if b"\x00" in raw[:4096]:
            raise TemporaryAttachmentError("unsupported_attachment_type", "Binary files are not supported as text attachments.")

        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise TemporaryAttachmentError("unsupported_attachment_type", "Text attachments must be UTF-8 encoded.") from exc

        normalized = "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")).strip()
        if not normalized:
            raise TemporaryAttachmentError("empty_attachment", "One of the attached text files is empty.")

        source_type: Literal["text", "markdown", "csv"] = "text"
        if suffix in {".md", ".markdown"} or content_type == "text/markdown":
            source_type = "markdown"
        elif suffix == ".csv" or content_type == "text/csv":
            source_type = "csv"

        warnings: list[str] = []
        if len(normalized) > MAX_TEXT_CHARS_PER_FILE:
            normalized = normalized[:MAX_TEXT_CHARS_PER_FILE]
            warnings.append("This text attachment was truncated.")

        return TemporaryTextAttachment(
            source_type=source_type,
            text=normalized,
            size_bytes=len(raw),
            warnings=warnings,
        )

    @staticmethod
    async def _reserve_byte_budget(byte_count: int) -> None:
        global _in_flight_bytes
        async with _byte_budget_lock:
            if _in_flight_bytes + byte_count > MAX_IN_FLIGHT_BYTES:
                raise TemporaryAttachmentError(
                    "temporary_attachment_capacity_exceeded",
                    "Temporary attachment capacity is busy. Please retry in a moment.",
                    status.HTTP_429_TOO_MANY_REQUESTS,
                )
            _in_flight_bytes += byte_count

    @staticmethod
    async def _release_byte_budget(byte_count: int) -> None:
        global _in_flight_bytes
        async with _byte_budget_lock:
            _in_flight_bytes = max(0, _in_flight_bytes - byte_count)
