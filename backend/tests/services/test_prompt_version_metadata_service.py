from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.prompt_version_metadata_service import PromptVersionMetadataService


@pytest.mark.asyncio
async def test_prepare_metadata_payload_preserves_short_explicit_summary():
    service = PromptVersionMetadataService()
    service._resolve_created_by = AsyncMock(return_value="Operator")
    service._generate_summaries = AsyncMock(
        return_value=SimpleNamespace(
            summary="This generated summary should not replace caller input.",
            full_summary="This generated summary should not be used.",
        )
    )

    payload = await service.prepare_metadata_payload(
        organization_id="org-1",
        prompt_name="demo-prompt",
        version=7,
        created_by="Operator",
        summary="Tighten opener for outbound calls",
        full_summary="Manually rewritten opening to be more direct for outbound buyers.",
        session=SimpleNamespace(),
    )

    assert payload["summary"] == "Tighten opener for outbound calls"
    assert (
        payload["full_summary"]
        == "Manually rewritten opening to be more direct for outbound buyers."
    )
    assert service._generate_summaries.await_count == 0
