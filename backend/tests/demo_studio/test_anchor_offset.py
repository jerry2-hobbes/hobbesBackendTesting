"""
Unit and integration tests for the Anchor video-timeline offset fix.

Anchor's managed browser takes a few seconds to boot before video capture
begins, so the first frame of the Anchor video does not correspond to the
moment our DB ``session.created_at`` is stamped.  The finalization pipeline
subtracts this offset from session-timebase values (trim start, keep ranges)
to align audio/video correctly in the exported recording.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from demo_studio.services.anchor_service import (
    AnchorBrowserService,
    AnchorRecording,
)
from demo_studio.services.session_service import DemoStudioSessionService

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
#  AnchorRecording parsing
# ---------------------------------------------------------------------------


def test_parse_iso_datetime_handles_z_suffix() -> None:
    parsed = AnchorBrowserService._parse_iso_datetime("2026-04-16T01:26:06.781Z")
    assert parsed == datetime(2026, 4, 16, 1, 26, 6, 781000, tzinfo=timezone.utc)


def test_parse_iso_datetime_preserves_explicit_offset() -> None:
    parsed = AnchorBrowserService._parse_iso_datetime("2026-04-16T01:26:06.781+00:00")
    assert parsed == datetime(2026, 4, 16, 1, 26, 6, 781000, tzinfo=timezone.utc)


def test_parse_iso_datetime_normalizes_naive_to_utc() -> None:
    parsed = AnchorBrowserService._parse_iso_datetime("2026-04-16T01:26:06.781")
    assert parsed is not None
    assert parsed.tzinfo == timezone.utc


def test_parse_iso_datetime_returns_none_for_invalid_input() -> None:
    assert AnchorBrowserService._parse_iso_datetime(None) is None
    assert AnchorBrowserService._parse_iso_datetime("") is None
    assert AnchorBrowserService._parse_iso_datetime("not-a-date") is None
    assert AnchorBrowserService._parse_iso_datetime(12345) is None


def test_parse_duration_ms_handles_decimal_seconds_string() -> None:
    # Verified real-world format from Anchor: decimal seconds as a string.
    assert AnchorBrowserService._parse_duration_ms("577.63333") == 577_633


def test_parse_duration_ms_handles_numeric_types() -> None:
    assert AnchorBrowserService._parse_duration_ms(10) == 10_000
    assert AnchorBrowserService._parse_duration_ms(10.5) == 10_500


def test_parse_duration_ms_handles_iso_8601_duration() -> None:
    assert AnchorBrowserService._parse_duration_ms("PT1M23S") == 83_000
    assert AnchorBrowserService._parse_duration_ms("PT1H2M3.5S") == 3_723_500
    assert AnchorBrowserService._parse_duration_ms("PT30S") == 30_000


def test_parse_duration_ms_returns_none_for_invalid_input() -> None:
    assert AnchorBrowserService._parse_duration_ms(None) is None
    assert AnchorBrowserService._parse_duration_ms("") is None
    assert AnchorBrowserService._parse_duration_ms("gibberish") is None
    assert AnchorBrowserService._parse_duration_ms(-5) is None
    assert AnchorBrowserService._parse_duration_ms(True) is None  # bool rejected


def test_parse_recordings_populates_created_at_and_duration() -> None:
    # Mirrors the real Anchor payload shape we verified via the live API.
    payload = {
        "data": {
            "count": 1,
            "items": [
                {
                    "id": "rec-123",
                    "is_primary": True,
                    "file_link": "https://anchor/file.mp4",
                    "suggested_file_name": "live_view.mp4",
                    "duration": "577.63333",
                    "size": 17660919,
                    "created_at": "2026-04-16T01:26:06.781Z",
                    "deleted_at": None,
                }
            ],
        }
    }
    recordings = AnchorBrowserService._parse_recordings(payload)
    assert len(recordings) == 1
    r = recordings[0]
    assert r.id == "rec-123"
    assert r.file_link == "https://anchor/file.mp4"
    assert r.is_primary is True
    assert r.suggested_file_name == "live_view.mp4"
    assert r.duration_ms == 577_633
    assert r.created_at == datetime(2026, 4, 16, 1, 26, 6, 781000, tzinfo=timezone.utc)


def test_parse_recordings_missing_new_fields_yields_none() -> None:
    # Backward compatibility: payloads without ``duration`` / ``created_at``
    # still parse and simply leave the fields as ``None``.
    payload = {
        "data": {
            "items": [
                {
                    "id": "rec-old",
                    "is_primary": True,
                    "file_link": "https://anchor/old.mp4",
                    "suggested_file_name": None,
                }
            ]
        }
    }
    recordings = AnchorBrowserService._parse_recordings(payload)
    assert len(recordings) == 1
    assert recordings[0].created_at is None
    assert recordings[0].duration_ms is None


# ---------------------------------------------------------------------------
#  _compute_anchor_offset_ms
# ---------------------------------------------------------------------------


def _make_service() -> DemoStudioSessionService:
    """Return a minimally-wired service instance for helper-method testing."""
    return DemoStudioSessionService(
        AsyncMock(),
        session_repository=AsyncMock(),
        event_repository=AsyncMock(),
    )


def _make_session(
    *,
    created_at: datetime | None = None,
    recording_end_ms: int | None = None,
):
    controls: dict = {}
    if recording_end_ms is not None:
        controls["recording_end_ms"] = recording_end_ms
    return SimpleNamespace(
        id=uuid.uuid4(),
        created_at=created_at,
        planned_walkthrough_json={"recording_controls": controls} if controls else None,
    )


def test_compute_anchor_offset_ms_returns_zero_without_metadata() -> None:
    service = _make_service()
    session = _make_session(created_at=datetime.now(timezone.utc))
    assert service._compute_anchor_offset_ms(session, None) == 0


def test_compute_anchor_offset_ms_returns_zero_when_session_created_at_missing() -> None:
    service = _make_service()
    session = _make_session(created_at=None)
    recording = AnchorRecording(
        id="r", file_link="x", is_primary=True, suggested_file_name=None,
        created_at=datetime.now(timezone.utc),
        duration_ms=60_000,
    )
    assert service._compute_anchor_offset_ms(session, recording) == 0


def test_compute_anchor_offset_ms_uses_created_at_minus_duration() -> None:
    """Real-world example from the live API inspection.

    session.created_at = 01:16:22.426
    anchor.created_at  = 01:26:06.781
    anchor.duration    = 577.63333 s

    Expected recording start = 01:26:06.781 - 577.633s = 01:16:29.148
    Expected offset = (01:16:29.148 - 01:16:22.426) = 6_722 ms
    """
    service = _make_service()
    session_created = datetime(2026, 4, 16, 1, 16, 22, 426_000, tzinfo=timezone.utc)
    anchor_created = datetime(2026, 4, 16, 1, 26, 6, 781_000, tzinfo=timezone.utc)
    recording = AnchorRecording(
        id="r", file_link="x", is_primary=True, suggested_file_name=None,
        created_at=anchor_created, duration_ms=577_633,
    )
    session = _make_session(created_at=session_created)

    offset = service._compute_anchor_offset_ms(session, recording)

    assert offset == 6_722


def test_compute_anchor_offset_ms_falls_back_to_duration_formula() -> None:
    """When ``anchor.created_at`` is missing, derive offset from
    ``recording_end_ms - duration_ms`` instead."""
    service = _make_service()
    session = _make_session(
        created_at=datetime.now(timezone.utc),
        recording_end_ms=65_000,
    )
    recording = AnchorRecording(
        id="r", file_link="x", is_primary=True, suggested_file_name=None,
        created_at=None, duration_ms=60_000,
    )
    assert service._compute_anchor_offset_ms(session, recording) == 5_000


def test_compute_anchor_offset_ms_prefers_offset_a_when_cross_check_agrees() -> None:
    service = _make_service()
    session_created = datetime(2026, 4, 16, 0, 0, 0, tzinfo=timezone.utc)
    # offset_A = 3000 ms (anchor started 3s after session created)
    anchor_created = session_created + timedelta(seconds=63)
    recording = AnchorRecording(
        id="r", file_link="x", is_primary=True, suggested_file_name=None,
        created_at=anchor_created, duration_ms=60_000,
    )
    # offset_B = recording_end_ms (63_100) - duration (60_000) = 3_100
    session = _make_session(created_at=session_created, recording_end_ms=63_100)

    # Both within tolerance — offset_A wins.
    assert service._compute_anchor_offset_ms(session, recording) == 3_000


def test_compute_anchor_offset_ms_uses_offset_a_when_cross_check_disagrees(
    caplog: pytest.LogCaptureFixture,
) -> None:
    service = _make_service()
    session_created = datetime(2026, 4, 16, 0, 0, 0, tzinfo=timezone.utc)
    # offset_A = 3000 ms
    anchor_created = session_created + timedelta(seconds=63)
    recording = AnchorRecording(
        id="r", file_link="x", is_primary=True, suggested_file_name=None,
        created_at=anchor_created, duration_ms=60_000,
    )
    # offset_B = 90_000 - 60_000 = 30_000 — diverges wildly from offset_A
    session = _make_session(created_at=session_created, recording_end_ms=90_000)

    with caplog.at_level("WARNING"):
        offset = service._compute_anchor_offset_ms(session, recording)

    assert offset == 3_000  # offset_A wins
    # Warning is logged about the drift.
    assert any("cross-check drift" in record.message for record in caplog.records)


def test_compute_anchor_offset_ms_clamps_negative_to_zero() -> None:
    """If Anchor's ``created_at`` is older than the session (unexpected but
    possible with clock skew), the offset must floor at 0 rather than going
    negative."""
    service = _make_service()
    session_created = datetime(2026, 4, 16, 0, 0, 10, tzinfo=timezone.utc)
    # anchor.created_at - duration = 5s before session.created_at
    anchor_created = datetime(2026, 4, 16, 0, 0, 5, tzinfo=timezone.utc)
    recording = AnchorRecording(
        id="r", file_link="x", is_primary=True, suggested_file_name=None,
        created_at=anchor_created, duration_ms=0,
    )
    session = _make_session(created_at=session_created)

    assert service._compute_anchor_offset_ms(session, recording) == 0


def test_compute_anchor_offset_ms_clamps_at_max() -> None:
    service = _make_service()
    session_created = datetime(2026, 4, 16, 0, 0, 0, tzinfo=timezone.utc)
    # Offset would be 300s = 300_000ms — way above the 120_000 cap
    anchor_created = session_created + timedelta(seconds=300)
    recording = AnchorRecording(
        id="r", file_link="x", is_primary=True, suggested_file_name=None,
        created_at=anchor_created, duration_ms=0,
    )
    session = _make_session(created_at=session_created)

    assert service._compute_anchor_offset_ms(session, recording) == 120_000


def test_compute_anchor_offset_ms_handles_tz_naive_session_created_at() -> None:
    """tz-naive ``session.created_at`` must be normalized to UTC so the
    subtraction against Anchor's tz-aware datetime does not raise."""
    service = _make_service()
    # Naive datetime (no tzinfo) — mimics older DB rows
    session_created = datetime(2026, 4, 16, 0, 0, 0)
    anchor_created = datetime(2026, 4, 16, 0, 0, 5, tzinfo=timezone.utc)
    recording = AnchorRecording(
        id="r", file_link="x", is_primary=True, suggested_file_name=None,
        created_at=anchor_created, duration_ms=0,
    )
    session = _make_session(created_at=session_created)

    # Expected: 5000 ms between them
    assert service._compute_anchor_offset_ms(session, recording) == 5_000


# ---------------------------------------------------------------------------
#  _shift_keep_ranges_ms
# ---------------------------------------------------------------------------


def test_shift_keep_ranges_ms_is_noop_for_zero_offset() -> None:
    ranges = [{"start_ms": 1000, "end_ms": 5000}]
    result = DemoStudioSessionService._shift_keep_ranges_ms(ranges, 0)
    # Same list reference — no allocation.
    assert result is ranges


def test_shift_keep_ranges_ms_is_noop_for_empty_input() -> None:
    ranges: list = []
    result = DemoStudioSessionService._shift_keep_ranges_ms(ranges, 5000)
    assert result is ranges


def test_shift_keep_ranges_ms_subtracts_offset() -> None:
    ranges = [
        {"start_ms": 3000, "end_ms": 8000},
        {"start_ms": 12000, "end_ms": 20000},
    ]
    result = DemoStudioSessionService._shift_keep_ranges_ms(ranges, 2000)
    assert result == [
        {"start_ms": 1000, "end_ms": 6000},
        {"start_ms": 10000, "end_ms": 18000},
    ]


def test_shift_keep_ranges_ms_floors_start_at_zero() -> None:
    ranges = [{"start_ms": 500, "end_ms": 8000}]
    result = DemoStudioSessionService._shift_keep_ranges_ms(ranges, 2000)
    # start_ms goes negative → floored to 0; end_ms still shifted.
    assert result == [{"start_ms": 0, "end_ms": 6000}]


def test_shift_keep_ranges_ms_preserves_end_none_eof_marker() -> None:
    ranges = [{"start_ms": 5000, "end_ms": None}]
    result = DemoStudioSessionService._shift_keep_ranges_ms(ranges, 2000)
    assert result == [{"start_ms": 3000, "end_ms": None}]


def test_shift_keep_ranges_ms_drops_collapsed_ranges() -> None:
    ranges = [
        {"start_ms": 0, "end_ms": 500},   # fully before the offset — collapses
        {"start_ms": 3000, "end_ms": 8000},
    ]
    result = DemoStudioSessionService._shift_keep_ranges_ms(ranges, 2000)
    # First range ends at 500 - 2000 = -1500 → dropped.
    assert result == [{"start_ms": 1000, "end_ms": 6000}]


def test_shift_keep_ranges_ms_drops_zero_width_ranges() -> None:
    # After shifting, start_ms == end_ms → dropped (zero duration).
    ranges = [{"start_ms": 1500, "end_ms": 3000}]
    result = DemoStudioSessionService._shift_keep_ranges_ms(ranges, 1500)
    # start = 0, end = 1500 — non-zero width, kept
    assert result == [{"start_ms": 0, "end_ms": 1500}]

    ranges = [{"start_ms": 2000, "end_ms": 3000}]
    result = DemoStudioSessionService._shift_keep_ranges_ms(ranges, 3000)
    # start = 0 (floored), end = 0 — zero width, dropped
    assert result == []
