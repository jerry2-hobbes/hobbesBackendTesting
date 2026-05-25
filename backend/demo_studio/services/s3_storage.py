"""
S3 storage for demo studio file uploads.

Files are stored in S3 so that any ECS task can retrieve them when
resolving a file chooser in the Anchor Browser session.  The browser
sandbox prevents reading filesystem paths, so we inject file bytes
directly via CDP — but we need a shared store for the bytes when
running multiple containers.

Objects are stored under ``{session_id}/{filename}`` with the
content-type preserved as S3 metadata.  A 24-hour lifecycle rule on the
bucket handles cleanup of abandoned sessions.
"""

from __future__ import annotations

import logging
import os

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

_BUCKET_NAME = os.getenv("DEMO_STUDIO_UPLOADS_BUCKET", "")
_s3_client = None


def _get_client():
    global _s3_client
    if _s3_client is None:
        region = os.getenv("AWS_DEFAULT_REGION", "us-west-2")
        _s3_client = boto3.client("s3", region_name=region)
    return _s3_client


def _key(session_id: str, filename: str) -> str:
    return f"{session_id}/{filename}"


def is_enabled() -> bool:
    """Return True if S3 storage is configured."""
    return bool(_BUCKET_NAME)


def put_file(
    session_id: str,
    filename: str,
    file_bytes: bytes,
    content_type: str,
) -> None:
    """Upload file bytes to S3."""
    if not _BUCKET_NAME:
        return
    try:
        _get_client().put_object(
            Bucket=_BUCKET_NAME,
            Key=_key(session_id, filename),
            Body=file_bytes,
            ContentType=content_type,
        )
        logger.info(
            "Stored %s (%d bytes) to S3 for session %s",
            filename,
            len(file_bytes),
            session_id,
        )
    except ClientError:
        logger.exception(
            "Failed to store %s to S3 for session %s", filename, session_id
        )
        raise


def get_file(session_id: str, filename: str) -> tuple[bytes, str]:
    """Retrieve file bytes and content-type from S3.

    Returns ``(file_bytes, content_type)``.
    Raises ``FileNotFoundError`` if the object doesn't exist.
    """
    if not _BUCKET_NAME:
        raise FileNotFoundError(
            f"S3 storage not configured; cannot retrieve {filename}"
        )
    try:
        response = _get_client().get_object(
            Bucket=_BUCKET_NAME,
            Key=_key(session_id, filename),
        )
        file_bytes = response["Body"].read()
        content_type = response.get("ContentType", "application/octet-stream")
        return file_bytes, content_type
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchKey":
            raise FileNotFoundError(
                f"File {filename!r} not found in S3 for session {session_id}"
            ) from exc
        raise


def list_files(session_id: str) -> list[str]:
    """Return filenames stored in S3 for *session_id*."""
    if not _BUCKET_NAME:
        return []
    client = _get_client()
    paginator = client.get_paginator("list_objects_v2")
    pages = paginator.paginate(Bucket=_BUCKET_NAME, Prefix=f"{session_id}/")
    filenames: list[str] = []
    prefix_len = len(f"{session_id}/")
    for page in pages:
        for obj in page.get("Contents", []):
            filenames.append(obj["Key"][prefix_len:])
    return filenames


def delete_session_files(session_id: str) -> None:
    """Delete all files for a session from S3 (best-effort)."""
    if not _BUCKET_NAME:
        return
    try:
        client = _get_client()
        paginator = client.get_paginator("list_objects_v2")
        pages = paginator.paginate(
            Bucket=_BUCKET_NAME, Prefix=f"{session_id}/"
        )
        objects_to_delete: list[dict[str, str]] = []
        for page in pages:
            for obj in page.get("Contents", []):
                objects_to_delete.append({"Key": obj["Key"]})

        if objects_to_delete:
            # S3 delete_objects accepts at most 1000 keys per request.
            for i in range(0, len(objects_to_delete), 1000):
                chunk = objects_to_delete[i : i + 1000]
                client.delete_objects(
                    Bucket=_BUCKET_NAME,
                    Delete={"Objects": chunk, "Quiet": True},
                )
            logger.info(
                "Deleted %d S3 object(s) for session %s",
                len(objects_to_delete),
                session_id,
            )
    except ClientError:
        logger.warning(
            "Failed to delete S3 objects for session %s",
            session_id,
            exc_info=True,
        )
