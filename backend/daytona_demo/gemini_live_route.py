"""Daytona Gemini Live WebSocket session orchestration."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect

from .gemini_live import (
    GeminiLiveNarrationGate,
    defer_gemini_browser_tool_call,
    gemini_live_display_text,
    handle_gemini_browser_tool_call,
    remote_browser_gemini_instructions,
    remote_browser_gemini_live_model,
    remote_browser_gemini_tools,
    send_gemini_live_event,
)
from .remote_browser import RemoteBrowserError, remote_browser_store
from .schemas import DaytonaAgentPolicyConfig, DaytonaRemoteBrowserAgentRunRequest
from .service import LABEL_ORGANIZATION_ID, daytona_demo_service

logger = logging.getLogger(__name__)


async def connect_daytona_remote_browser_gemini_live_session(
    *,
    websocket: WebSocket,
    sandbox_id: str,
    session_id: str,
    organization_id: str,
    model: str,
    auth_bypass_enabled: Callable[[], bool],
    execute_remote_browser_agent_run: Callable[..., Awaitable[Any]],
) -> None:
    await websocket.accept()
    if not auth_bypass_enabled():
        await send_gemini_live_event(
            websocket,
            "error",
            {"message": "Gemini Live WebSocket is currently enabled only for Daytona dev auth-bypass testing."},
        )
        await websocket.close(code=1008)
        return

    api_key = os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GOOGLE_API_KEY", "").strip()
    if not api_key:
        await send_gemini_live_event(
            websocket,
            "error",
            {"message": "GEMINI_API_KEY or GOOGLE_API_KEY is required for Gemini Live browser control."},
        )
        await websocket.close(code=1011)
        return

    try:
        sandbox = await daytona_demo_service.describe_sandbox(sandbox_id)
        sandbox_org_id = sandbox.labels.get(LABEL_ORGANIZATION_ID) or sandbox.organization_id
        if sandbox_org_id != organization_id:
            raise RemoteBrowserError("Sandbox not found for this organization.")
        browser_session = await remote_browser_store.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
    except Exception as exc:
        await send_gemini_live_event(websocket, "error", {"message": str(exc)})
        await websocket.close(code=1008)
        return

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    gemini_model = model.strip() or remote_browser_gemini_live_model()
    gemini_max_actions = max(1, min(12, int(os.getenv("GEMINI_LIVE_BROWSER_MAX_ACTIONS", "8"))))
    active_goal_text = ""
    last_transcript_goal_text = ""
    browser_ready_notice_sent = False
    action_history: list[dict[str, Any]] = []
    browser_goal_lock = asyncio.Lock()
    browser_goal_tasks: set[asyncio.Task[None]] = set()
    narration_gate = GeminiLiveNarrationGate(websocket)
    config = {
        "response_modalities": ["AUDIO"],
        "system_instruction": remote_browser_gemini_instructions(
            sandbox_id=sandbox_id,
            session_id=session_id,
        ),
        "input_audio_transcription": {},
        "output_audio_transcription": {},
    }

    async def run_backend_browser_goal(gemini_session: Any, goal: str) -> None:
        nonlocal active_goal_text
        clean_goal = goal.strip()
        if not clean_goal:
            return
        if browser_goal_lock.locked():
            await send_gemini_live_event(
                websocket,
                "status",
                {
                    "kind": "working",
                    "message": "A browser action is already running; I will finish that before starting another.",
                },
            )
            return

        async with browser_goal_lock:
            active_goal_text = clean_goal
            action_history.clear()
            last_backend_narration = ""
            await send_gemini_live_event(
                websocket,
                "browser_action_started",
                {"goal": clean_goal},
            )
            await send_gemini_live_event(
                websocket,
                "status",
                {
                    "kind": "working",
                    "message": "Running the browser demo flow from the backend visual agent.",
                },
            )

            async def send_backend_narration(text: str, *, phase: str, step_index: int | None = None) -> None:
                nonlocal last_backend_narration
                narration = re.sub(r"\s+", " ", text).strip()
                if not narration or narration == last_backend_narration:
                    return
                last_backend_narration = narration
                narration_id = str(uuid4())
                await send_gemini_live_event(
                    websocket,
                    "gemini_narration_started",
                    {
                        "narration_id": narration_id,
                        "phase": phase,
                        "step_index": step_index,
                        "text": narration,
                    },
                )
                await narration_gate.speak_and_wait(
                    gemini_session,
                    narration_id=narration_id,
                    narration_prompt=(
                        "Speak this backend-approved demo narration exactly and briefly. "
                        "Use a natural account-executive walkthrough tone. "
                        "Do not add browser claims, do not say you cannot see the page, and do not ask a follow-up. "
                        f"Narration: {narration}"
                    ),
                )

            async def emit_agent_event(event: str, data: dict[str, Any]) -> None:
                await send_gemini_live_event(websocket, f"agent_{event}", data)
                step_index = int(data.get("step_index") or 0) or None
                if event == "action_planned":
                    narration = str(data.get("narration") or "").strip()
                    selected_command = data.get("selected_command") if isinstance(data.get("selected_command"), dict) else None
                    if narration and not selected_command:
                        await send_backend_narration(
                            narration,
                            phase="discovery_or_finish",
                            step_index=step_index,
                        )
                elif event == "action_started":
                    command = data.get("command") if isinstance(data.get("command"), dict) else {}
                    command_type = str(command.get("type") or "")
                    point = {
                        "x": command.get("x"),
                        "y": command.get("y"),
                    }
                    if command_type in {"click", "click_at", "point", "hover"} and isinstance(point["x"], int | float) and isinstance(point["y"], int | float):
                        await send_gemini_live_event(
                            websocket,
                            "action_started",
                            {
                                "type": "click" if command_type in {"click", "click_at"} else command_type,
                                "x": round(float(point["x"])),
                                "y": round(float(point["y"])),
                                "rationale": str(data.get("narration") or "Taking the next browser action."),
                            },
                        )
                elif event == "action_completed":
                    command_result = data.get("command_result") if isinstance(data.get("command_result"), dict) else {}
                    command_type = str(command_result.get("type") or "")
                    point = {
                        "x": command_result.get("x"),
                        "y": command_result.get("y"),
                    }
                    if command_type in {"click", "smart_click", "click_at", "point", "hover"} and isinstance(point["x"], int | float) and isinstance(point["y"], int | float):
                        await send_gemini_live_event(
                            websocket,
                            "action_completed",
                            {
                                "type": "click" if command_type in {"click", "smart_click", "click_at"} else command_type,
                                "x": round(float(point["x"])),
                                "y": round(float(point["y"])),
                                "rationale": "Backend visual agent completed the browser action.",
                            },
                        )
                elif event == "page_wait_started":
                    await send_gemini_live_event(
                        websocket,
                        "status",
                        {
                            "kind": "working",
                            "message": "Waiting for the page to update before deciding the next step.",
                        },
                    )
                elif event == "post_action_observed":
                    assessment = data.get("screen_state_assessment") if isinstance(data.get("screen_state_assessment"), dict) else {}
                    summary = str(assessment.get("summary") or "").strip()
                    if summary:
                        await send_backend_narration(
                            summary,
                            phase="post_step",
                            step_index=step_index,
                        )
                        await send_gemini_live_event(
                            websocket,
                            "status",
                            {
                                "kind": "working",
                                "message": summary,
                            },
                        )

            request = DaytonaRemoteBrowserAgentRunRequest(
                organization_id=organization_id,
                user_request=clean_goal,
                previous_steps=[],
                planner="visual",
                mode="act",
                max_steps=min(6, gemini_max_actions),
                max_candidates=12,
                policy=DaytonaAgentPolicyConfig(
                    mode="interactive",
                    allowed_actions=["highlight", "point", "scroll", "click", "click_at", "type"],
                ),
            )
            result = await execute_remote_browser_agent_run(
                sandbox_id=sandbox_id,
                session_id=session_id,
                request=request,
                session=browser_session,
                emit=emit_agent_event,
            )
            await send_gemini_live_event(
                websocket,
                "browser_action_completed",
                {
                    "goal": clean_goal,
                    "status": result.status,
                    "step_count": len(result.executed_steps),
                },
            )
            await send_gemini_live_event(
                websocket,
                "task_finished",
                {
                    "status": result.status,
                    "summary": (
                        f"Backend visual agent {result.status}; "
                        f"ran {len(result.executed_steps)} step{'s' if len(result.executed_steps) != 1 else ''}."
                    ),
                    "result": result.model_dump(mode="json"),
                },
            )
            ran_browser_action = any(
                isinstance(step, dict) and isinstance(step.get("selected_command"), dict)
                for step in result.executed_steps
            )
            if not ran_browser_action:
                return
            final_observation = result.next_step.get("post_action_observation") if isinstance(result.next_step, dict) else None
            final_narration_id = str(uuid4())
            await send_gemini_live_event(
                websocket,
                "gemini_narration_started",
                {
                    "narration_id": final_narration_id,
                    "phase": "final_summary",
                    "step_index": None,
                    "text": "Wrapping up the walkthrough.",
                },
            )
            await narration_gate.speak_and_wait(
                gemini_session,
                narration_id=final_narration_id,
                narration_prompt="\n".join(
                    [
                        "Narrate the completed browser demo flow in one or two natural AE-style sentences.",
                        "Do not claim you are about to click or navigate; the backend visual agent has already completed the browser actions.",
                        f"Original user request: {clean_goal}",
                        f"Run status: {result.status}",
                        f"Steps executed: {len(result.executed_steps)}",
                        f"Final observed state: {json.dumps(final_observation or result.next_step or {}, ensure_ascii=False)[:2500]}",
                    ]
                ),
            )

    async def interrupt_current_turn(*, reason: str, cancel_browser_goals: bool = True) -> None:
        await narration_gate.cancel(reason=reason)
        if not cancel_browser_goals:
            return
        current_task = asyncio.current_task()
        tasks_to_cancel = [
            task
            for task in list(browser_goal_tasks)
            if task is not current_task and not task.done()
        ]
        if not tasks_to_cancel:
            return
        logger.info("Gemini Live interrupt canceling %s browser goal task(s): reason=%s", len(tasks_to_cancel), reason)
        for task in tasks_to_cancel:
            task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.wait(tasks_to_cancel, timeout=0.8)
        await send_gemini_live_event(
            websocket,
            "status",
            {
                "kind": "working",
                "message": "Interrupted the current response.",
            },
        )

    def _discard_goal_task(done_task: asyncio.Task[None]) -> None:
        browser_goal_tasks.discard(done_task)
        with contextlib.suppress(asyncio.CancelledError):
            exc = done_task.exception()
            if isinstance(exc, WebSocketDisconnect):
                return
            if exc:
                logger.error(
                    "Gemini Live backend browser goal failed",
                    exc_info=(type(exc), exc, exc.__traceback__),
                )

    def start_backend_browser_goal(gemini_session: Any, goal: str) -> None:
        task = asyncio.create_task(run_backend_browser_goal(gemini_session, goal))
        browser_goal_tasks.add(task)
        task.add_done_callback(_discard_goal_task)

    async def speak_browser_ready(gemini_session: Any) -> None:
        ready_text = "The live Hobbes sandbox is visible now. I can drive it from here."
        narration_id = str(uuid4())
        await send_gemini_live_event(
            websocket,
            "browser_ready",
            {"narration_id": narration_id, "text": ready_text},
        )
        await narration_gate.speak_and_wait(
            gemini_session,
            narration_id=narration_id,
            narration_prompt=(
                "Speak this exact browser-ready message to the user now. "
                "Do not add anything else. "
                f"Message: {ready_text}"
            ),
        )

    async def receive_from_widget(gemini_session: Any) -> None:
        nonlocal active_goal_text, browser_ready_notice_sent
        user_input_started = False
        audio_chunk_count = 0
        pending_audio = bytearray()
        while True:
            try:
                payload = await websocket.receive_json()
                event_type = str(payload.get("type") or "")
                if event_type == "text":
                    text = str(payload.get("text") or "").strip()
                    if not text:
                        continue
                    logger.info("Gemini Live widget event: text length=%s", len(text))
                    await interrupt_current_turn(reason="user_text")
                    start_backend_browser_goal(gemini_session, text)
                    user_input_started = True
                elif event_type == "audio":
                    data = payload.get("data")
                    if not isinstance(data, str) or not data:
                        continue
                    decoded_audio = base64.b64decode(data)
                    if not decoded_audio:
                        continue
                    if audio_chunk_count == 0:
                        await interrupt_current_turn(reason="user_audio")
                    audio_chunk_count += 1
                    mime_type = str(payload.get("mime_type") or "audio/pcm;rate=16000")
                    if audio_chunk_count == 1 or audio_chunk_count % 20 == 0:
                        logger.info(
                            "Gemini Live widget event: audio chunk=%s bytes=%s mime=%s",
                            audio_chunk_count,
                            len(decoded_audio),
                            mime_type,
                        )
                    pending_audio.extend(decoded_audio)
                elif event_type == "audio_end":
                    logger.info(
                        "Gemini Live widget event: audio_end chunks=%s bytes=%s",
                        audio_chunk_count,
                        len(pending_audio),
                    )
                    if not pending_audio:
                        continue
                    # Keep spoken-user turns audio-only. Gemini Live currently rejects
                    # some mixed video/text/audio turns after browser microphone input.
                    # The model can call observe_browser after interpreting speech.
                    await gemini_session.send_realtime_input(
                        audio=types.Blob(
                            data=bytes(pending_audio),
                            mimeType="audio/pcm;rate=16000",
                        )
                    )
                    await gemini_session.send_realtime_input(audio_stream_end=True)
                    pending_audio.clear()
                    audio_chunk_count = 0
                    user_input_started = True
                elif event_type == "observe":
                    logger.info("Gemini Live widget event: observe")
                    await gemini_session.send_realtime_input(
                        text="The widget requested a browser refresh. Use observe_browser if you need current page context."
                    )
                elif event_type == "narration_playback_finished":
                    narration_id = str(payload.get("narration_id") or "").strip()
                    if narration_id:
                        await narration_gate.note_playback_finished(narration_id)
                elif event_type == "interrupt":
                    logger.info("Gemini Live widget event: interrupt")
                    await interrupt_current_turn(reason="user_interrupt")
                elif event_type == "browser_ready":
                    if browser_ready_notice_sent:
                        continue
                    browser_ready_notice_sent = True
                    logger.info("Gemini Live widget event: browser_ready")
                    task = asyncio.create_task(speak_browser_ready(gemini_session))
                    browser_goal_tasks.add(task)
                    task.add_done_callback(_discard_goal_task)
                elif event_type == "close":
                    break
            except WebSocketDisconnect:
                break
            except Exception:
                logger.exception("Gemini Live widget receive/send failed")
                with contextlib.suppress(Exception):
                    await send_gemini_live_event(
                        websocket,
                        "error",
                        {"message": "Gemini Live input failed; restart voice control and try again."},
                    )
                break

    try:
        async with client.aio.live.connect(model=gemini_model, config=config) as gemini_session:
            await send_gemini_live_event(
                websocket,
                "ready",
                {
                    "model": gemini_model,
                    "input_audio_format": "audio/pcm;rate=16000",
                    "output_audio_format": "audio/pcm;rate=24000",
                },
            )
            widget_task = asyncio.create_task(receive_from_widget(gemini_session))
            while not widget_task.done():
                async for message in gemini_session.receive():
                    if message.server_content:
                        content = message.server_content
                        if content.input_transcription and getattr(content.input_transcription, "text", None):
                            transcript_text = str(content.input_transcription.text or "").strip()
                            if (
                                transcript_text
                                and transcript_text != last_transcript_goal_text
                                and not action_history
                            ):
                                active_goal_text = transcript_text
                                last_transcript_goal_text = transcript_text
                                start_backend_browser_goal(gemini_session, transcript_text)
                            await send_gemini_live_event(
                                websocket,
                                "input_transcript",
                                {"text": content.input_transcription.text},
                            )
                        if content.output_transcription and getattr(content.output_transcription, "text", None):
                            display_text = gemini_live_display_text(content.output_transcription.text)
                            if display_text:
                                await send_gemini_live_event(
                                    websocket,
                                    "output_transcript",
                                    {
                                        "narration_id": narration_gate.current_speech_id(),
                                        "text": display_text,
                                    },
                                )
                        model_turn = content.model_turn
                        parts = model_turn.parts if model_turn and model_turn.parts else []
                        for part in parts:
                            display_text = gemini_live_display_text(part.text)
                            if display_text:
                                logger.info("Gemini Live direct text: %s", display_text[:300])
                                narration_gate.note_model_output()
                                await send_gemini_live_event(websocket, "text", {"text": display_text})
                            inline_data = part.inline_data
                            if inline_data and inline_data.data:
                                mime_type = getattr(inline_data, "mime_type", None) or getattr(
                                    inline_data,
                                    "mimeType",
                                    None,
                                ) or "audio/pcm;rate=24000"
                                if mime_type.startswith("audio/"):
                                    narration_gate.note_model_output()
                                    await send_gemini_live_event(
                                        websocket,
                                        "audio",
                                        {
                                            "narration_id": narration_gate.current_speech_id(),
                                            "mime_type": mime_type,
                                            "data": base64.b64encode(inline_data.data).decode("ascii"),
                                        },
                                    )
                        await narration_gate.note_server_content(gemini_session, content)
                    if message.tool_call:
                        for function_call in message.tool_call.function_calls or []:
                            if await narration_gate.browser_tools_paused():
                                logger.info(
                                    "Gemini Live deferred tool during narration: name=%s",
                                    str(function_call.name or ""),
                                )
                                await defer_gemini_browser_tool_call(
                                    gemini_session,
                                    function_call,
                                    (
                                        "Narration is still in progress. Wait for the continuation turn before "
                                        "calling the next browser tool."
                                    ),
                                )
                                continue
                            await handle_gemini_browser_tool_call(
                                websocket=websocket,
                                gemini_session=gemini_session,
                                browser_session=browser_session,
                                function_call=function_call,
                                active_goal=active_goal_text,
                                action_history=action_history,
                                max_actions=gemini_max_actions,
                                narration_gate=narration_gate,
                            )
            widget_task.cancel()
            for task in list(browser_goal_tasks):
                task.cancel()
    except WebSocketDisconnect:
        return
    except Exception as exc:
        logger.exception("Gemini Live browser control failed")
        with contextlib.suppress(Exception):
            await send_gemini_live_event(websocket, "error", {"message": str(exc)})
            await websocket.close(code=1011)
