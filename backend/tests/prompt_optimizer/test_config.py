from types import SimpleNamespace

import pytest

from prompt_optimizer.config import generate_optimizer_text


class _FakeResponsesAPI:
    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(output_text='{"status":"ready"}')


class _FakeOpenAIClient:
    def __init__(self):
        self.responses = _FakeResponsesAPI()


@pytest.mark.asyncio
async def test_generate_optimizer_text_omits_temperature_for_openai_responses():
    client = _FakeOpenAIClient()

    result = await generate_optimizer_text(
        client,
        model="gpt-5.4",
        prompt="hello",
        temperature=0.2,
        max_output_tokens=256,
        timeout_seconds=30,
    )

    assert result == '{"status":"ready"}'
    assert len(client.responses.calls) == 1
    assert "temperature" not in client.responses.calls[0]
    assert client.responses.calls[0]["model"] == "gpt-5.4"
    assert client.responses.calls[0]["input"] == "hello"
    assert client.responses.calls[0]["max_output_tokens"] == 256
    assert client.responses.calls[0]["timeout"] == 30
    assert client.responses.calls[0]["reasoning"] == {"effort": "high"}


@pytest.mark.asyncio
async def test_generate_optimizer_text_allows_custom_reasoning_effort():
    client = _FakeOpenAIClient()

    await generate_optimizer_text(
        client,
        model="gpt-5.4-mini",
        prompt="hello",
        temperature=0.2,
        max_output_tokens=128,
        timeout_seconds=15,
        reasoning_effort="low",
    )

    assert client.responses.calls[0]["reasoning"] == {"effort": "low"}
