from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from video_segmentation.services import action_boundary_service
from video_segmentation.services.action_boundary_service import ActionBoundaryService

pytestmark = pytest.mark.unit


def test_build_context_from_events_derives_boundaries_and_episodes() -> None:
    service = ActionBoundaryService()

    context = service.build_context_from_events(
        [
            {
                "event_type": "click",
                "relative_ms": 0,
                "page_url": "https://app.example.com/dashboard",
                "event_data": {"selector": {"dataTestId": "dashboard-link"}},
            },
            {
                "event_type": "scroll",
                "relative_ms": 1800,
                "page_url": "https://app.example.com/dashboard",
                "event_data": {"scrollY": 100},
            },
            {
                "event_type": "scroll",
                "relative_ms": 4000,
                "page_url": "https://app.example.com/dashboard",
                "event_data": {"scrollY": 1200},
            },
            {
                "event_type": "navigation",
                "relative_ms": 9000,
                "page_url": "https://app.example.com/settings",
                "event_data": {"url": "https://app.example.com/settings"},
            },
            {
                "event_type": "click",
                "relative_ms": 9600,
                "page_url": "https://app.example.com/settings",
                "event_data": {"selector": {"id": "save-button"}},
            },
        ]
    )

    assert context["event_count"] == 5
    assert context["hard_boundaries"] == [
        {
            "time_seconds": 9.0,
            "reason": "navigation to https://app.example.com/settings",
        }
    ]
    assert context["soft_boundaries"] == [
        {
            "time_seconds": 4.0,
            "reason": "large scroll jump (1100px)",
        }
    ]
    assert len(context["episodes"]) == 2
    assert context["episodes"][0]["primary_action"] == "scroll"
    assert context["episodes"][1]["primary_action"] == "navigation"
    assert "navigation to https://app.example.com/settings" in context["timeline_summary"]


@pytest.mark.asyncio
async def test_build_context_from_storage_path_reads_json_bytes(monkeypatch) -> None:
    service = ActionBoundaryService()
    payload = json.dumps(
        [
            {
                "event_type": "click",
                "relative_ms": 500,
                "page_url": "https://app.example.com/dashboard",
                "event_data": {"selector": {"dataTestId": "open-report"}},
            }
        ]
    ).encode("utf-8")

    monkeypatch.setattr(
        action_boundary_service,
        "storage_service",
        SimpleNamespace(download_file=lambda storage_path: payload),
    )

    context = await service.build_context_from_storage_path("browserbase/events.json")

    assert context["event_count"] == 1
    assert context["episodes"][0]["summary"] == "click around open-report on https://app.example.com/dashboard"


def test_summarize_segment_window_returns_primary_action() -> None:
    service = ActionBoundaryService()
    context = {
        "episodes": [
            {
                "start_time": 0.0,
                "end_time": 4.0,
                "actions": ["click", "input"],
                "page_url": "https://app.example.com/dashboard",
                "summary": "click around filters on https://app.example.com/dashboard",
            },
            {
                "start_time": 8.0,
                "end_time": 10.0,
                "actions": ["navigation"],
                "page_url": "https://app.example.com/settings",
                "summary": "navigation on https://app.example.com/settings",
            },
        ]
    }

    summary = service.summarize_segment_window(0.0, 5.0, context)

    assert summary == {
        "primary_action": "click",
        "action_count": 2,
        "page_url": "https://app.example.com/dashboard",
        "episodes": [
            {
                "start_time": 0.0,
                "end_time": 4.0,
                "summary": "click around filters on https://app.example.com/dashboard",
            }
        ],
    }


def test_build_context_from_events_ignores_mousemove_as_primary_action() -> None:
    service = ActionBoundaryService()

    context = service.build_context_from_events(
        [
            {
                "event_type": "mousemove",
                "relative_ms": 0,
                "page_url": "https://app.example.com/dashboard",
                "event_data": {},
            },
            {
                "event_type": "mousemove",
                "relative_ms": 120,
                "page_url": "https://app.example.com/dashboard",
                "event_data": {},
            },
            {
                "event_type": "click",
                "relative_ms": 240,
                "page_url": "https://app.example.com/dashboard",
                "event_data": {"selector": {"dataTestId": "filters"}},
            },
        ]
    )

    assert context["episodes"][0]["primary_action"] == "click"
    assert context["episodes"][0]["summary"] == "click around filters on https://app.example.com/dashboard"
