from __future__ import annotations

import asyncio

import pytest
from fastapi import WebSocketDisconnect

from daytona_demo.browser_observation import (
    hobbes_demo_page_context,
    hobbes_demo_tracks_for_prompt,
)
from daytona_demo.gemini_live import (
    GeminiLiveNarrationGate,
    defer_gemini_browser_tool_call,
    gemini_live_display_text,
    remote_browser_gemini_goal_prompt,
    remote_browser_gemini_instructions,
    remote_browser_gemini_live_model,
    remote_browser_gemini_tools,
    send_gemini_live_event,
    send_gemini_live_text_turn,
)


@pytest.mark.unit
def test_gemini_live_display_text_preserves_normal_text() -> None:
    assert gemini_live_display_text("  Here is the current Sessions page.  ") == "Here is the current Sessions page."


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    [
        'response:act_browser{rationale:"Clicking Sessions",target_id:"rb_el_5"}',
        'act_browser{rationale:"Clicking Sessions",target_id:"rb_el_5"}',
        'observe_browser{reason:"Need context"}',
        'finish_browser_task{summary:"Done"}',
    ],
)
def test_gemini_live_display_text_filters_tool_leaks(text: str) -> None:
    assert gemini_live_display_text(text) == ""


@pytest.mark.unit
def test_gemini_live_display_text_unwraps_internal_narration_echo() -> None:
    text = (
        "Your spoken sentence should be: I'm opening the Integrations page so you can "
        "see the HubSpot configuration options. Speak this audible narration now. We're now on the"
    )

    assert gemini_live_display_text(text) == (
        "I'm opening the Integrations page so you can see the HubSpot configuration options."
    )


@pytest.mark.unit
def test_gemini_live_display_text_filters_internal_narration_directives() -> None:
    assert gemini_live_display_text("Speak this exact browser-ready message to the user now.") == ""


@pytest.mark.unit
def test_remote_browser_gemini_live_model_uses_env(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_LIVE_MODEL", " gemini-custom-live ")

    assert remote_browser_gemini_live_model() == "gemini-custom-live"


@pytest.mark.unit
def test_remote_browser_gemini_live_model_falls_back(monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_LIVE_MODEL", raising=False)

    assert remote_browser_gemini_live_model() == "gemini-3.1-flash-live-preview"


@pytest.mark.unit
def test_remote_browser_gemini_tools_expose_expected_browser_actions() -> None:
    tools = remote_browser_gemini_tools()
    declarations = tools[0]["function_declarations"]

    assert {tool["name"] for tool in declarations} == {
        "observe_browser",
        "act_browser",
        "wait_for_page",
        "move_demo_cursor",
        "finish_browser_task",
    }
    act_browser = next(tool for tool in declarations if tool["name"] == "act_browser")
    assert act_browser["parameters"]["properties"]["type"]["enum"] == ["click", "hover", "scroll", "key"]


@pytest.mark.unit
def test_remote_browser_gemini_prompts_include_session_and_goal_context() -> None:
    instructions = remote_browser_gemini_instructions(
        sandbox_id="sandbox-123",
        session_id="session-456",
    )
    goal_prompt = remote_browser_gemini_goal_prompt(
        user_text="Walk me through Maya and Ravi",
        max_actions=6,
    )

    assert "sandbox-123" in instructions
    assert "session-456" in instructions
    assert "If you ask the user a question, stop and wait" in instructions
    assert "Run lightweight discovery for broad demo requests" in instructions
    assert "Inbound sales conversion" in instructions
    assert "Finance systems and integrations" in instructions
    assert "Core Hobbes platform route context" in instructions
    assert "/integrations (Integrations)" in instructions
    assert "Walk me through Maya and Ravi" in goal_prompt
    assert "Action budget for this goal: 6." in goal_prompt
    assert "choose the best canonical Hobbes demo track" in goal_prompt


@pytest.mark.unit
def test_hobbes_demo_page_context_includes_demo_tracks() -> None:
    context = hobbes_demo_page_context(
        {
            "path": "/knowledge-gaps",
            "title": "Knowledge Gaps",
            "visible_text": "Knowledge Gaps Pricing CRM Security",
        },
        [],
    )

    assert context["route_hint"] == "knowledge_gaps"
    assert context["route_label"] == "Knowledge Gaps"
    assert context["demo_tracks"][0]["name"] == "Inbound sales conversion"
    assert "Knowledge Gaps" in hobbes_demo_tracks_for_prompt()


@pytest.mark.unit
def test_hobbes_demo_page_context_uses_core_platform_route_context() -> None:
    context = hobbes_demo_page_context(
        {
            "path": "/integrations",
            "title": "Integrations",
            "visible_text": "Integrations HubSpot Attio Slack Webhooks",
        },
        [],
    )

    assert context["route_hint"] == "integrations"
    assert context["route_label"] == "Integrations"
    assert "HubSpot" in context["route_context"]["context"]


class FakeWebSocket:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        if self.fail:
            raise RuntimeError('Cannot call "send" once a close message has been sent')
        self.sent.append(payload)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_gemini_live_event_wraps_payload() -> None:
    websocket = FakeWebSocket()

    await send_gemini_live_event(websocket, "status", {"message": "Ready"})

    assert websocket.sent == [{"event": "status", "data": {"message": "Ready"}}]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_gemini_live_event_maps_closed_socket_runtime() -> None:
    with pytest.raises(WebSocketDisconnect):
        await send_gemini_live_event(FakeWebSocket(fail=True), "status", {})


class FakeGeminiSession:
    def __init__(self) -> None:
        self.inputs: list[dict] = []
        self.tool_responses: list[dict] = []

    async def send_realtime_input(self, **kwargs) -> None:
        self.inputs.append(kwargs)

    async def send_tool_response(self, **kwargs) -> None:
        self.tool_responses.append(kwargs)


class FakeFunctionCall:
    id = "function-call-1"
    name = "act_browser"
    args = {"type": "click", "rationale": "Clicking."}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_gemini_live_text_turn_trims_and_skips_blank_text() -> None:
    session = FakeGeminiSession()

    await send_gemini_live_text_turn(session, "  hello  ")
    await send_gemini_live_text_turn(session, "   ")

    assert session.inputs == [{"text": "hello"}]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_defer_gemini_browser_tool_call_returns_tool_response() -> None:
    session = FakeGeminiSession()

    await defer_gemini_browser_tool_call(
        session,
        FakeFunctionCall(),
        "Narration is still in progress.",
    )

    response = session.tool_responses[0]["function_responses"].response
    assert response["ok"] is False
    assert response["error"] == "browser_tools_paused"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_narration_gate_cancel_releases_wait_and_emits_interrupt() -> None:
    websocket = FakeWebSocket()
    session = FakeGeminiSession()
    gate = GeminiLiveNarrationGate(websocket)

    task = asyncio.create_task(
        gate.speak_and_wait(
            session,
            narration_id="narration-1",
            narration_prompt="Say hello.",
            timeout_seconds=10,
            playback_timeout_seconds=10,
            post_wait_seconds=0,
        )
    )
    await asyncio.sleep(0)

    await gate.cancel(reason="user_text")
    await asyncio.wait_for(task, timeout=1)

    assert session.inputs == [{"text": "Say hello."}]
    assert websocket.sent[-1] == {
        "event": "narration_interrupted",
        "data": {"narration_id": "narration-1", "reason": "user_text"},
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_narration_gate_pauses_browser_tools_until_canceled() -> None:
    websocket = FakeWebSocket()
    session = FakeGeminiSession()
    gate = GeminiLiveNarrationGate(websocket)

    await gate.speak_then_continue(
        session,
        narration_prompt="Say what just happened.",
        continuation_prompt="Continue after narration.",
    )

    assert await gate.browser_tools_paused() is True
    await gate.cancel(reason="test")
    assert await gate.browser_tools_paused() is False
