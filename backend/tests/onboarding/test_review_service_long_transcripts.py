from __future__ import annotations

from types import SimpleNamespace

import pytest

from onboarding.services.review_service import (
    REVIEW_TRANSCRIPT_CHUNK_CHARS,
    ReviewService,
)


pytestmark = pytest.mark.unit


class _FakeMessages:
    def __init__(self):
        self.prompts = []

    async def create(self, **kwargs):
        prompt = kwargs["messages"][0]["content"]
        self.prompts.append(prompt)
        if "Chunk summaries:" in prompt:
            text = "You described pricing across every provided chunk."
        else:
            text = "Chunk summary"
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)])


@pytest.mark.asyncio
async def test_review_summary_chunks_long_topic_transcripts() -> None:
    service = ReviewService.__new__(ReviewService)
    fake_messages = _FakeMessages()
    service.client = SimpleNamespace(messages=fake_messages)

    transcript = "a" * (REVIEW_TRANSCRIPT_CHUNK_CHARS * 2 + 100)

    summary = await service._summarize_topic_transcript(
        topic_name="Pricing",
        topic_description="",
        company_name="Digit",
        transcript=transcript,
    )

    assert summary == "You described pricing across every provided chunk."
    chunk_prompts = [
        prompt for prompt in fake_messages.prompts if "This is chunk" in prompt
    ]
    final_prompts = [
        prompt for prompt in fake_messages.prompts if "Chunk summaries:" in prompt
    ]
    assert len(chunk_prompts) == 3
    assert len(final_prompts) == 1
    assert "do not say the conversation was cut off" in chunk_prompts[0]
    assert "Avoid saying the conversation was cut off" in chunk_prompts[0]
