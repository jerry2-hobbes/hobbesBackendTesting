from __future__ import annotations

import sys
import uuid
from types import SimpleNamespace

import pytest

import video_segmentation.segmentation_router_support as segmentation_router_support
import voice_pipeline.documentation_router as documentation_router
import voice_pipeline.videos_router_support as videos_router_support


@pytest.mark.asyncio
async def test_documentation_prompt_sync_uses_runtime_sections_only(monkeypatch):
    calls = []

    async def _fake_sync(org_id, runtime_sections_only=False):
        calls.append((org_id, runtime_sections_only))
        return True

    monkeypatch.setitem(
        sys.modules,
        "voice_pipeline.services.sales_agent_service",
        SimpleNamespace(
            sync_sales_agent_prompt_snapshot_for_org_id=_fake_sync,
        ),
    )

    org_id = uuid.uuid4()
    await documentation_router._sync_org_prompt_snapshot(org_id)

    assert calls == [(org_id, True)]


@pytest.mark.asyncio
async def test_segment_trigger_uses_runtime_sections_only(monkeypatch):
    calls = []
    scheduled = []

    async def _fake_sync(org_id, runtime_sections_only=False):
        calls.append((org_id, runtime_sections_only))
        return True

    def _fake_create_task(coro):
        scheduled.append(coro)
        return None

    monkeypatch.setitem(
        sys.modules,
        "voice_pipeline.services.sales_agent_service",
        SimpleNamespace(
            sync_sales_agent_prompt_snapshot_for_org_id=_fake_sync,
        ),
    )
    monkeypatch.setattr(segmentation_router_support.asyncio, "create_task", _fake_create_task)

    org_id = uuid.uuid4()
    segmentation_router_support.trigger_prompt_snapshot_sync(SimpleNamespace(warning=lambda *a, **k: None), org_id)

    assert len(scheduled) == 1
    await scheduled[0]
    assert calls == [(org_id, True)]


@pytest.mark.asyncio
async def test_video_prompt_refresh_uses_runtime_sections_only(monkeypatch):
    calls = []

    async def _fake_sync(org_id, runtime_sections_only=False):
        calls.append((org_id, runtime_sections_only))
        return True

    monkeypatch.setitem(
        sys.modules,
        "voice_pipeline.services.sales_agent_service",
        SimpleNamespace(
            sync_sales_agent_prompt_snapshot_for_org_id=_fake_sync,
        ),
    )

    org_id = uuid.uuid4()
    logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    await videos_router_support.refresh_video_prompt_snapshot(logger, org_id)

    assert calls == [(org_id, True)]
