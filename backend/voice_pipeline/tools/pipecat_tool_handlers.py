"""
Tool handlers for the Pipecat voice agent.

This is a separate copy of tool handlers specifically for the Pipecat agent,
allowing customization of tool behavior for the STT/LLM/TTS pipeline without
affecting the Gemini Live agent.

Key differences from original tool_handlers.py:
- Can be customized for Pipecat-specific behavior
- Tool response formatting optimized for text LLM (not speech-to-speech)
- Integrated Langfuse tracing for tool calls
"""

import datetime as dt
import time
from typing import Any, Callable, Dict, Optional, TYPE_CHECKING
from loguru import logger
from pipecat.frames.frames import FunctionCallResultProperties
from pipecat.services.llm_service import FunctionCallParams

from voice_pipeline.content_variants import (
    humanize_playlist_group,
    resolve_segment_playlist_group,
    resolve_segment_playlist_policy,
    set_session_playlist_group,
)
from voice_pipeline.core.models import PhoneCallSession
from voice_pipeline.config import phone_config
from voice_pipeline.services.search.local_video_search_service import LocalVideoSearchService

# Import for type hints only to avoid circular imports
if TYPE_CHECKING:
    from services.langfuse_service import ConversationTrace


def _post_content_narration_instruction(content_label: str = "content") -> str:
    """Instruction returned to the LLM after visible content has been displayed."""

    label = (content_label or "content").strip() or "content"
    return (
        f"The {label} is now visible to the user. Speak now in one concise, "
        "natural response: orient them to what is visible, connect it to their "
        "request or goal, and continue or offer the next relevant step. Do not "
        "mention tool names, internal IDs, paths, or implementation details."
    )


async def _persist_tool_call(
    session: PhoneCallSession,
    tool_name: str,
    tool_call_id: str,
    inputs: Optional[Dict[str, Any]],
    outputs: Optional[Dict[str, Any]],
    duration_ms: int,
    success: bool,
    error_code: Optional[str] = None,
) -> None:
    """Persist a tool call record to the database.

    Opens a fresh DB session, commits via repository, and never lets failures
    propagate to the caller. If session_recording_id is not available yet, the
    call is written with call_id only and later backfilled once the recording is
    created.
    """

    try:
        from db.postgres.postgres_session import get_postgres_session
        from db.repositories.session_tool_call_repository import SessionToolCallRepository

        async with get_postgres_session() as db:
            repo = SessionToolCallRepository(db)
            await repo.add_tool_call(
                session_id=str(session.session_recording_id) if session.session_recording_id else None,
                call_id=str(session.call_id),
                tool_call_data={
                    "tool_name": tool_name,
                    "status": "success" if success else "error",
                    "error_code": error_code,
                    "duration_ms": duration_ms,
                    "inputs_json": inputs,
                    "outputs_json": outputs,
                    "metadata_json": {"pipecat_tool_call_id": tool_call_id} if tool_call_id else None,
                },
            )
    except Exception as exc:
        logger.warning("[PERSIST_TOOL_CALL] Failed to persist %s tool call: %s", tool_name, exc)


def create_replay_video_handler(
    session: PhoneCallSession,
    websocket: Any,
    conversation_trace: Optional["ConversationTrace"] = None,
) -> Callable:
    """
    Create a handler for the replay_video tool.

    Args:
        session: The phone call session.
        websocket: The WebSocket connection to send messages to the widget.
        conversation_trace: Optional Langfuse conversation trace for unified tracing.

    Returns:
        Handler function for replay_video.
    """
    async def _replay_video_handler(params: FunctionCallParams) -> None:
        tool_call_id = params.tool_call_id
        arguments = dict(params.arguments or {})
        result_callback = params.result_callback
        start_time = time.time()
        logger.info(
            "[VIDEO_REPLAY] replay_video tool invoked (call_id=%s, tool_call_id=%s, args=%s)",
            session.call_id,
            tool_call_id,
            arguments,
        )

        # Helper function to convert values to searchable strings
        def to_str(value):
            if isinstance(value, list):
                return " ".join(str(item) for item in value)
            return str(value) if value else ""

        # Extract query parameter (optional)
        query = (arguments or {}).get("query", "").lower().strip()

        # Check if any videos have been shown
        if not session.video_history:
            logger.info("[VIDEO_REPLAY] No videos in history yet")
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "replay_video", tool_call_id, arguments, None,
                duration_ms, success=False, error_code="no_videos_in_history",
            )
            await result_callback({
                "ok": False,
                "error": "No videos have been shown yet in this conversation. Please search for a video first.",
            })
            return

        # Search through history (newest first) for matching video
        matched_entry = None

        if query:
            # Search for query in video metadata
            for entry in reversed(session.video_history):
                segment = entry["segment"]
                # Build searchable text from all relevant fields including custom metadata
                searchable_text = " ".join([
                    to_str(segment.get("visual_description", "")),
                    to_str(segment.get("custom_label", "")),
                    to_str(segment.get("custom_description", "")),
                    to_str(segment.get("custom_tags", [])),
                ]).lower()

                if query in searchable_text:
                    matched_entry = entry
                    logger.info(f"[VIDEO_REPLAY] Found match for '{query}': {segment.get('custom_label') or 'Unknown'}")
                    break

        # If no query provided or no match found, use most recent
        if not matched_entry:
            matched_entry = session.video_history[-1]
            logger.info(f"[VIDEO_REPLAY] Using most recent video: {matched_entry['segment'].get('custom_label') or 'Unknown'}")

        segment = matched_entry["segment"]
        playback_start = segment.get("playback_start_time", segment.get("start_time", 0))
        playback_end = segment.get("playback_end_time", segment.get("end_time", 0))

        # Re-send video/DOM to widget
        widget_message = None
        try:
            # Check if segment has DOM recording data (rrweb recording instead of video)
            custom_metadata = segment.get('custom_metadata', {})
            dom_recording = custom_metadata.get('dom_recording') if custom_metadata else None

            if dom_recording and dom_recording.get('storage_url'):
                # Send DOM segment message for rrweb playback
                dom_start = dom_recording.get('start_offset', segment.get('start_time', 0))
                widget_message = {
                    "type": "dom_segment",
                    "query": matched_entry.get("user_query", "replay"),
                    "dom_recording_url": dom_recording.get('storage_url'),
                    "audio_url": dom_recording.get('audio_url'),
                    "start_time": dom_start,
                    "end_time": segment.get('end_time', 0),
                    "segment_start_time": segment.get('start_time', 0),
                    "speech_transcript": segment.get('speech_transcript', ''),
                    "visual_description": segment.get('visual_description', ''),
                    "scene_text": segment.get('scene_text', ''),
                    "custom_label": segment.get('custom_label'),
                    "custom_description": segment.get('custom_description'),
                    "custom_tags": segment.get('custom_tags', []),
                    "content_type": segment.get('content_type'),
                    "thumbnail_url": segment.get('thumbnail_url', ''),
                }
                await websocket.send_json(widget_message)
                logger.info(
                    f"[VIDEO_REPLAY] ✓ Sent DOM segment to widget: {segment.get('custom_label') or segment.get('segment_id', 'Unknown')} "
                    f"({segment.get('start_time', 0):.1f}s-{segment.get('end_time', 0):.1f}s)"
                )
            else:
                # Send regular video segment message
                widget_message = {
                    "type": "video_segment",
                    "query": matched_entry.get("user_query", "replay"),
                    "video_url": segment.get('media_url', ''),
                    "start_time": playback_start,
                    "end_time": playback_end,
                    "speech_transcript": segment.get('speech_transcript', ''),
                    "visual_description": segment.get('visual_description', ''),
                    "scene_text": segment.get('scene_text', ''),
                    "citation": True,  # Mark as citation-based result
                    "custom_label": segment.get('custom_label'),
                    "custom_description": segment.get('custom_description'),
                    "custom_tags": segment.get('custom_tags', []),
                    "content_type": segment.get('content_type'),
                }
                await websocket.send_json(widget_message)
                logger.info(
                    f"[VIDEO_REPLAY] ✓ Sent video to widget: {segment.get('custom_label') or segment.get('segment_id', 'Unknown')} "
                    f"({playback_start:.1f}s-{playback_end:.1f}s)"
                )
        except Exception as e:
            logger.error(f"[VIDEO_REPLAY] Failed to send video to widget: {e}", exc_info=True)
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "replay_video", tool_call_id, arguments, None,
                duration_ms, success=False, error_code="websocket_send_failed",
            )
            await result_callback({
                "ok": False,
                "error": f"Failed to replay video: {str(e)}",
            })
            return

        tool_response = {
            "ok": True,
            "replay": True,
            "widget_visible": True,
            "speakable": True,
            "assistant_instruction": _post_content_narration_instruction("replayed segment"),
            "top_segment": {
                "label": segment.get("custom_label"),
                "content_type": segment.get("content_type"),
                "tags": segment.get("custom_tags", []),
                "ai_context": segment.get("ai_context"),
                "description": segment.get("custom_description"),
                "visual_description": segment.get("visual_description"),
                "speech_transcript": segment.get("speech_transcript"),
                "scene_text": segment.get("scene_text"),
            },
        }

        # Trace tool call to Langfuse
        if conversation_trace:
            duration_ms = int((time.time() - start_time) * 1000)
            conversation_trace.add_tool_call(
                tool_name="replay_video",
                inputs=arguments or {},
                outputs={"label": segment.get("custom_label"), "ok": True},
                duration_ms=duration_ms,
                success=True,
                metadata={"segment_id": str(segment.get("segment_id", ""))},
            )

        # Persist tool call to database
        duration_ms = int((time.time() - start_time) * 1000)
        await _persist_tool_call(
            session, "replay_video", tool_call_id, arguments, widget_message,
            duration_ms, success=True,
        )

        await result_callback(tool_response)
        logger.info("[VIDEO_REPLAY] Tool completed successfully")

    return _replay_video_handler


def create_show_presentation_slide_handler(
    session: PhoneCallSession,
    websocket: Any,
    conversation_trace: Optional["ConversationTrace"] = None,
) -> Callable:
    """
    Create a handler for the show_presentation_slide tool.

    Args:
        session: The phone call session.
        websocket: The WebSocket connection to send messages to the widget.
        conversation_trace: Optional Langfuse conversation trace for unified tracing.

    Returns:
        Handler function for show_presentation_slide.
    """
    async def _show_presentation_slide_handler(params: FunctionCallParams) -> None:
        tool_call_id = params.tool_call_id
        arguments = dict(params.arguments or {})
        result_callback = params.result_callback
        from voice_pipeline.services.sales_agent.slide_resolution import (
            resolve_slide_for_tool_call,
        )

        start_time = time.time()
        logger.info(
            "[PRESENTATION_SLIDE] show_presentation_slide tool invoked (call_id={}, tool_call_id={}, args={})",
            session.call_id,
            tool_call_id,
            arguments,
        )

        # Extract parameters
        args = arguments or {}
        slide_number = args.get("slide_number")
        context_text = args.get("context", "")
        requested_deck_title = args.get("deck_title")

        resolution = await resolve_slide_for_tool_call(
            session=session,
            slide_number=slide_number,
            requested_deck_title=requested_deck_title,
        )

        if resolution.error or not resolution.slide:
            logger.warning(
                "[PRESENTATION_SLIDE] Resolution failed (code={}): {}",
                resolution.error_code,
                resolution.error,
            )
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session,
                "show_presentation_slide",
                tool_call_id,
                arguments,
                None,
                duration_ms,
                success=False,
                error_code=resolution.error_code or "resolution_failed",
            )
            await result_callback({
                "ok": False,
                "error": resolution.error or "Failed to resolve slide",
            })
            return

        target_slide = resolution.slide

        # Send slide to widget
        try:
            slide_message = {
                "type": "presentation_slide",
                "slide_number": target_slide.slide_number,
                "image_url": target_slide.image_url,
                "title": target_slide.title,
                "content_summary": target_slide.content_summary,
                "key_points": target_slide.key_points,
                "visual_description": target_slide.visual_description,
                "context": context_text,
                "deck_title": resolution.deck_title,
                "deck_id": str(resolution.deck_id) if resolution.deck_id else None,
                "playlist_group": getattr(target_slide, "playlist_group", None),
            }

            await websocket.send_json(slide_message)
            logger.info(
                "[PRESENTATION_SLIDE] ✓ Sent slide {} (deck='{}'): {}",
                target_slide.slide_number,
                resolution.deck_title or "(single deck)",
                target_slide.title,
            )
            logger.info(
                "[PRESENTATION_SLIDE] WebSocket message payload: {}",
                slide_message
            )

        except Exception as e:
            logger.error(
                "[PRESENTATION_SLIDE] Failed to send slide to widget: {}",
                str(e),
                exc_info=True
            )
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "show_presentation_slide", tool_call_id, arguments, None,
                duration_ms, success=False, error_code="websocket_send_failed",
            )
            await result_callback({
                "ok": False,
                "error": f"Failed to send slide: {str(e)}"
            })
            return

        # Return structured slide data only; avoid prompt-like message text.
        tool_response = {
            "ok": True,
            "widget_visible": True,
            "speakable": True,
            "assistant_instruction": _post_content_narration_instruction("slide"),
            "slide_number": target_slide.slide_number,
            "title": target_slide.title,
            "content_summary": target_slide.content_summary,
            "total_slides": len(session.presentation_slides),
            "key_points": target_slide.key_points,
            "visual_description": target_slide.visual_description,
            "deck_title": resolution.deck_title,
            "deck_id": str(resolution.deck_id) if resolution.deck_id else None,
            "playlist_group": getattr(target_slide, "playlist_group", None),
        }

        # Trace tool call to Langfuse
        if conversation_trace:
            duration_ms = int((time.time() - start_time) * 1000)
            conversation_trace.add_tool_call(
                tool_name="show_presentation_slide",
                inputs=arguments or {},
                outputs={
                    "slide_number": target_slide.slide_number,
                    "title": target_slide.title,
                    "deck_title": resolution.deck_title,
                    "ok": True,
                },
                duration_ms=duration_ms,
                success=True,
            )

        # Persist tool call to database
        duration_ms = int((time.time() - start_time) * 1000)
        await _persist_tool_call(
            session, "show_presentation_slide", tool_call_id, arguments, slide_message,
            duration_ms, success=True,
        )

        await result_callback(tool_response)
        logger.info("[PRESENTATION_SLIDE] Tool completed successfully")

    return _show_presentation_slide_handler


def create_schedule_meeting_handler(
    session: PhoneCallSession,
    websocket: Any,
    conversation_trace: Optional["ConversationTrace"] = None,
) -> Callable:
    """
    Create a handler for the schedule_meeting tool.

    Args:
        session: The phone call session.
        websocket: The WebSocket connection to send messages to the widget.
        conversation_trace: Optional Langfuse conversation trace for unified tracing.

    Returns:
        Handler function for schedule_meeting.
    """
    async def _schedule_meeting_handler(params: FunctionCallParams) -> None:
        tool_call_id = params.tool_call_id
        arguments = dict(params.arguments or {})
        result_callback = params.result_callback
        start_time = time.time()
        logger.info(
            "[CALENDAR_BOOKING] schedule_meeting tool invoked (call_id=%s, tool_call_id=%s, args=%s)",
            session.call_id,
            tool_call_id,
            arguments,
        )

        # Extract parameters - auto-populate contact info from the session when available
        email_from_args = (arguments or {}).get("email")
        email = email_from_args or session.email or session.metadata.get("email")
        name_from_args = (arguments or {}).get("name")
        name = name_from_args or session.name or session.metadata.get("name")

        # Log source of email for debugging
        email_source = "arguments" if email_from_args else ("session" if session.email else "metadata")
        if email:
            logger.info(f"[CALENDAR_BOOKING] Using email: {email} (from {email_source})")
        else:
            logger.info("[CALENDAR_BOOKING] No email available; calendar will open without email prefill")

        # Get calendar link: prefer session-level (from sales agent config), fallback to system default
        cal_link = session.calendar_link or phone_config.cal_com_link

        if not cal_link:
            logger.warning("schedule_meeting aborted: CAL_COM_LINK not configured")
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "schedule_meeting", tool_call_id, arguments, None,
                duration_ms, success=False, error_code="cal_com_not_configured",
            )
            await result_callback({
                "ok": False,
                "error": "Calendar booking not available (Cal.com not configured)",
            })
            return

        try:
            # Prepare calendar message with prefilled data
            calendar_message = {
                "type": "calendar_booking",
                "cal_link": cal_link,
                "prefill": {},
            }

            if email:
                calendar_message["prefill"]["email"] = email
            if name:
                calendar_message["prefill"]["name"] = name

            # Send calendar booking message to widget
            await websocket.send_json(calendar_message)
            logger.info(
                f"[CALENDAR_BOOKING] Sent calendar modal to widget: {cal_link} (email: {email})"
            )

            tool_response = {
                "ok": True,
                "calendar_booking_opened": True,
                "widget_visible": True,
                "prefill_email": email,
                "prefill_name": name,
            }

            # Trace tool call to Langfuse
            if conversation_trace:
                duration_ms = int((time.time() - start_time) * 1000)
                conversation_trace.add_tool_call(
                    tool_name="schedule_meeting",
                    inputs={"email": email, "name": name},
                    outputs={"ok": True},
                    duration_ms=duration_ms,
                    success=True,
                )

            # Persist tool call to database
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "schedule_meeting", tool_call_id, arguments, calendar_message,
                duration_ms, success=True,
            )

            await result_callback(tool_response)
            logger.info("[CALENDAR_BOOKING] Tool completed successfully")

        except Exception as e:
            logger.error(f"[CALENDAR_BOOKING] Failed to send calendar to widget: {e}", exc_info=True)
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "schedule_meeting", tool_call_id, arguments, None,
                duration_ms, success=False, error_code="websocket_send_failed",
            )
            await result_callback({
                "ok": False,
                "error": f"Failed to display calendar: {str(e)}",
            })

    return _schedule_meeting_handler


def _build_widget_message(segment: dict, segment_data: dict) -> dict:
    """Build a widget message (dom_segment or video_segment) from segment data.

    Args:
        segment: The processed segment dict with normalized keys.
        segment_data: The raw segment data from the DB (contains custom_metadata).

    Returns:
        A dict ready to be sent via websocket.send_json.
    """
    custom_metadata = segment_data.get('custom_metadata', {})
    dom_recording = custom_metadata.get('dom_recording') if custom_metadata else None
    playback_start = segment.get('playback_start_time', segment.get('start_time', 0))
    playback_end = segment.get('playback_end_time', segment.get('end_time', 0))

    if dom_recording and dom_recording.get('storage_url'):
        # DOM segment — use start_offset (relative to rrweb FullSnapshot), NOT absolute start_time
        dom_start = dom_recording.get('start_offset', segment.get('start_time', 0))
        return {
            "type": "dom_segment",
            "dom_recording_url": dom_recording.get('storage_url'),
            "audio_url": dom_recording.get('audio_url'),
            "start_time": dom_start,
            "end_time": segment.get('end_time', 0),
            "segment_start_time": segment.get('start_time', 0),
            "speech_transcript": segment.get('speech_transcript', ''),
            "visual_description": segment.get('visual_description', ''),
            "scene_text": segment.get('scene_text', ''),
            "custom_label": segment.get('custom_label'),
            "custom_description": segment.get('custom_description'),
            "custom_tags": segment.get('custom_tags', []),
            "content_type": segment.get('content_type'),
            "thumbnail_url": segment.get('thumbnail_url', ''),
            "ai_context": segment.get('ai_context', ''),
            "playlist_group": segment.get("playlist_group"),
            "playlist_policy": segment.get("playlist_policy"),
        }
    else:
        return {
            "type": "video_segment",
            "video_url": segment.get('media_url', ''),
            "start_time": playback_start,
            "end_time": playback_end,
            "speech_transcript": segment.get('speech_transcript', ''),
            "visual_description": segment.get('visual_description', ''),
            "scene_text": segment.get('scene_text', ''),
            "custom_label": segment.get('custom_label'),
            "custom_description": segment.get('custom_description'),
            "custom_tags": segment.get('custom_tags', []),
            "content_type": segment.get('content_type'),
            "ai_context": segment.get('ai_context', ''),
            "playlist_group": segment.get("playlist_group"),
            "playlist_policy": segment.get("playlist_policy"),
        }


def _build_segment(segment_data: dict) -> dict:
    """Normalize raw segment data from the DB into a consistent segment dict."""
    return {
        "file_id": segment_data.get("video_id"),
        "segment_id": segment_data.get("segment_id"),
        "filename": segment_data.get("filename", ""),
        "title": segment_data.get("title", ""),
        "start_time": segment_data.get("start_time", 0),
        "end_time": segment_data.get("end_time", 0),
        "start_time_formatted": segment_data.get("start_time_formatted", ""),
        "end_time_formatted": segment_data.get("end_time_formatted", ""),
        "playback_start_time": segment_data.get("playback_start_time", segment_data.get("start_time", 0)),
        "playback_end_time": segment_data.get("playback_end_time", segment_data.get("end_time", 0)),
        "speech_transcript": segment_data.get("speech_transcript", ""),
        "visual_description": segment_data.get("visual_description", ""),
        "scene_text": segment_data.get("scene_text", ""),
        "media_url": segment_data.get("media_url", ""),
        "thumbnail_url": segment_data.get("thumbnail_url", ""),
        "custom_label": segment_data.get("label"),
        "custom_description": segment_data.get("description"),
        "custom_tags": segment_data.get("tags", []),
        "ai_context": segment_data.get("ai_context"),
        "content_type": segment_data.get("content_type"),
        "overview_position": segment_data.get("overview_position"),
        "custom_metadata": segment_data.get("custom_metadata", {}),
        "playlist_group": segment_data.get("playlist_group"),
        "playlist_policy": segment_data.get("playlist_policy"),
    }


def _get_playlist_constraints(segment_data_list: list[dict]) -> tuple[Optional[str], Optional[str]]:
    """
    Return the shared playlist group for a request, or an error when the
    requested segments violate explicit playlist controls.
    """
    video_ids = {str(segment_data.get("video_id")) for segment_data in segment_data_list if segment_data.get("video_id")}
    policies = {
        resolve_segment_playlist_policy(segment_data)
        for segment_data in segment_data_list
    }
    policies.discard(None)

    if len(video_ids) > 1 and "standalone" in policies:
        return None, (
            "One or more requested segments are marked standalone and cannot be mixed with other videos. "
            "Choose segments from a single video, or use only videos marked mixable."
        )

    playlist_groups = {
        resolve_segment_playlist_group(segment_data)
        for segment_data in segment_data_list
    }
    playlist_groups.discard(None)

    if len(playlist_groups) > 1:
        groups = ", ".join(humanize_playlist_group(v) for v in sorted(playlist_groups))
        return None, (
            f"Requested segments span multiple playlist groups ({groups}). "
            "Keep the playlist in one group and do not mix unrelated playlist lanes."
        )

    return next(iter(playlist_groups), None), None


def create_fetch_video_segment_handler(
    session: PhoneCallSession,
    websocket: Any,
    conversation_trace: Optional["ConversationTrace"] = None,
) -> Callable:
    """
    Create a handler for the fetch_video_segment tool.

    Supports prompt-facing segment refs with backward-compatible segment ID fallback.

    Args:
        session: The phone call session.
        websocket: The WebSocket connection to send messages to the widget.
        conversation_trace: Optional Langfuse conversation trace for unified tracing.

    Returns:
        Handler function for fetch_video_segment.
    """
    async def _fetch_video_segment_handler(params: FunctionCallParams) -> None:
        tool_call_id = params.tool_call_id
        arguments = dict(params.arguments or {})
        result_callback = params.result_callback
        start_time = time.time()
        from voice_pipeline.core.models import ActivePlaylist

        args = arguments or {}
        segment_refs_param = args.get("segment_refs")
        segment_ref_param = args.get("segment_ref")
        segment_ids_param = args.get("segment_ids")
        segment_id_param = args.get("segment_id")

        requested_identifiers: list[str]
        identifier_mode: str

        # Prefer segment_ref(s) when available; keep segment_id(s) for compatibility.
        if segment_refs_param and isinstance(segment_refs_param, list) and len(segment_refs_param) > 0:
            requested_identifiers = [str(segment_ref) for segment_ref in segment_refs_param]
            identifier_mode = "segment_refs"
        elif segment_ref_param:
            requested_identifiers = [str(segment_ref_param)]
            identifier_mode = "segment_ref"
        elif segment_ids_param and isinstance(segment_ids_param, list) and len(segment_ids_param) > 0:
            requested_identifiers = [str(segment_id) for segment_id in segment_ids_param]
            identifier_mode = "segment_ids"
        elif segment_id_param:
            requested_identifiers = [str(segment_id_param)]
            identifier_mode = "segment_id"
        else:
            logger.warning("[FETCH_VIDEO_SEGMENT] No segment refs or IDs provided")
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "fetch_video_segment", tool_call_id, arguments, None,
                duration_ms, success=False, error_code="missing_segment_id",
            )
            await result_callback({
                "ok": False,
                "error": "segment_ref, segment_refs, segment_id, or segment_ids is required",
            })
            return

        org_id = (
            session.metadata.get("organization_id")
            or session.metadata.get("org_id")
            or session.metadata.get("organizationId")
        )

        if not org_id:
            logger.warning(
                "[FETCH_VIDEO_SEGMENT] organization_id missing in session metadata. "
                f"Available keys: {list(session.metadata.keys())}"
            )
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "fetch_video_segment", tool_call_id, arguments, None,
                duration_ms, success=False, error_code="missing_organization_id",
            )
            await result_callback({
                "ok": False,
                "error": "organization_id missing; cannot fetch video",
            })
            return

        try:
            from uuid import UUID

            try:
                org_uuid = UUID(str(org_id))
            except ValueError:
                logger.error(f"[FETCH_VIDEO_SEGMENT] Invalid organization_id format: {org_id}")
                duration_ms = int((time.time() - start_time) * 1000)
                await _persist_tool_call(
                    session, "fetch_video_segment", tool_call_id, arguments, None,
                    duration_ms, success=False, error_code="invalid_organization_id",
                )
                await result_callback({"ok": False, "error": "Invalid organization ID format"})
                return

            video_search_service = LocalVideoSearchService()
            if identifier_mode in {"segment_ref", "segment_refs"}:
                cached_ref_map = getattr(session, "segment_ref_map", None) or {}
                if cached_ref_map:
                    resolved_ids = await video_search_service.resolve_segment_references(
                        requested_identifiers,
                        org_uuid,
                        reference_map=cached_ref_map,
                    )
                else:
                    resolved_ids = await video_search_service.resolve_segment_references(
                        requested_identifiers,
                        org_uuid,
                    )
                unresolved_refs = [
                    segment_ref
                    for segment_ref in requested_identifiers
                    if segment_ref not in resolved_ids
                ]
                if unresolved_refs:
                    missing_ref = unresolved_refs[0]
                    logger.error(
                        "[FETCH_VIDEO_SEGMENT] Segment ref %s not found for org %s",
                        missing_ref,
                        org_uuid,
                    )
                    duration_ms = int((time.time() - start_time) * 1000)
                    await _persist_tool_call(
                        session, "fetch_video_segment", tool_call_id, arguments, None,
                        duration_ms, success=False, error_code="segment_not_found",
                    )
                    await result_callback({
                        "ok": False,
                        "error": f"Segment '{missing_ref}' not found in catalog",
                    })
                    return
                ids_to_fetch = [resolved_ids[segment_ref] for segment_ref in requested_identifiers]
            else:
                ids_to_fetch = requested_identifiers

            is_multi = len(ids_to_fetch) > 1

            logger.info(
                "[FETCH_VIDEO_SEGMENT] tool invoked "
                f"(call_id={session.call_id}, mode={identifier_mode}, "
                f"requested={requested_identifiers}, resolved_ids={ids_to_fetch}, multi={is_multi})"
            )

            # --- Playlist guard check ---
            if session.active_playlist:
                elapsed = (dt.datetime.now(dt.timezone.utc) - session.active_playlist.started_at).total_seconds()

                if elapsed > 300:
                    # Timeout: 5 minutes → clear stale guard
                    logger.info("[FETCH_VIDEO_SEGMENT] Playlist guard timed out (%.0fs), clearing", elapsed)
                    session.active_playlist = None
                else:
                    total = len(session.active_playlist.segment_ids)
                    narrated = session.active_playlist.narrated_count

                    # If the playlist has finished (all segments narrated), block
                    # ALL tool calls until the user actually responds.  This
                    # prevents Gemini's auto-continuation from looping.
                    if narrated >= total:
                        logger.info(
                            "[FETCH_VIDEO_SEGMENT] Blocked: playlist finished (%d/%d) — "
                            "waiting for user input before allowing new segments",
                            narrated, total,
                        )
                        duration_ms = int((time.time() - start_time) * 1000)
                        await _persist_tool_call(
                            session, "fetch_video_segment", tool_call_id, arguments, None,
                            duration_ms, success=False, error_code="playlist_finished_guard",
                        )
                        await result_callback({
                            "ok": False,
                            "error": "playlist_finished_guard",
                            "error_code": "playlist_finished_guard",
                            "guard_active": True,
                            "speakable": False,
                        }, properties=FunctionCallResultProperties(run_llm=False))
                        return

                    active_ids = set(session.active_playlist.segment_ids)
                    requested_ids = set(ids_to_fetch)
                    is_same_or_subset = requested_ids.issubset(active_ids)

                    logger.info(
                        "[FETCH_VIDEO_SEGMENT] Blocked: playlist still active (%d/%d narrated, same_or_subset=%s)",
                        narrated,
                        total,
                        is_same_or_subset,
                    )
                    duration_ms = int((time.time() - start_time) * 1000)
                    await _persist_tool_call(
                        session, "fetch_video_segment", tool_call_id, arguments, None,
                        duration_ms, success=False, error_code="playlist_already_playing",
                    )
                    await result_callback({
                        "ok": False,
                        "error": "playlist_already_playing",
                        "error_code": "playlist_already_playing",
                        "guard_active": True,
                        "speakable": False,
                    }, properties=FunctionCallResultProperties(run_llm=False))
                    return

            # Fetch all requested segment payloads in one query, preserving playlist order below.
            segments = []
            segment_data_list = []
            get_segments_by_ids = getattr(video_search_service, "get_segments_by_ids", None)
            segment_payloads = (
                await get_segments_by_ids(segment_ids=ids_to_fetch, organization_id=org_uuid)
                if callable(get_segments_by_ids)
                else {}
            )
            for sid in ids_to_fetch:
                logger.info(f"[FETCH_VIDEO_SEGMENT] Fetching segment: {sid}")
                seg_data = segment_payloads.get(str(sid))
                if not seg_data:
                    seg_data = await video_search_service.get_segment_by_id(
                        segment_id=sid,
                        organization_id=org_uuid,
                    )
                if not seg_data:
                    logger.error(f"[FETCH_VIDEO_SEGMENT] Segment {sid} not found for org {org_uuid}")
                    duration_ms = int((time.time() - start_time) * 1000)
                    await _persist_tool_call(
                        session, "fetch_video_segment", tool_call_id, arguments, None,
                        duration_ms, success=False, error_code="segment_not_found",
                    )
                    await result_callback({
                        "ok": False,
                        "error": f"Segment '{sid}' not found in catalog",
                    })
                    return
                segment = _build_segment(seg_data)
                segments.append(segment)
                segment_data_list.append(seg_data)

            playlist_group, playlist_error = _get_playlist_constraints(segment_data_list)
            if playlist_error:
                logger.warning("[FETCH_VIDEO_SEGMENT] %s", playlist_error)
                duration_ms = int((time.time() - start_time) * 1000)
                await _persist_tool_call(
                    session, "fetch_video_segment", tool_call_id, arguments, None,
                    duration_ms, success=False, error_code="playlist_constraints_violation",
                )
                await result_callback({
                    "ok": False,
                    "error": playlist_error,
                })
                return

            if playlist_group:
                set_session_playlist_group(session, playlist_group)

            # Send to widget
            sent_widget_message = None
            try:
                if is_multi:
                    # Multi-segment: send ONE segment_playlist message
                    widget_segments = []
                    for seg, seg_data in zip(segments, segment_data_list):
                        widget_msg = _build_widget_message(seg, seg_data)
                        widget_segments.append(widget_msg)

                    playlist_message = {
                        "type": "segment_playlist",
                        "segments": widget_segments,
                        "playlist_group": playlist_group,
                    }
                    await websocket.send_json(playlist_message)
                    sent_widget_message = playlist_message

                    # Activate playlist guard. Narration starts only after the
                    # dedicated playlist narration frames arrive from the widget.
                    session.active_playlist = ActivePlaylist(
                        segment_ids=ids_to_fetch,
                        total=len(ids_to_fetch),
                        narrated_count=0,
                    )
                else:
                    # Single segment: send individual dom_segment or video_segment
                    widget_msg = _build_widget_message(segments[0], segment_data_list[0])
                    await websocket.send_json(widget_msg)
                    sent_widget_message = widget_msg

                    # Single segment clears any existing guard (new intent)
                    session.active_playlist = None
                    session.metadata.pop("awaiting_initial_playlist_narration", None)

                # Track all segments in session history
                for sid, seg in zip(ids_to_fetch, segments):
                    session.video_history.append({
                        "shown_at": dt.datetime.now(dt.timezone.utc),
                        "segment_id": sid,
                        "segment": seg,
                    })

            except Exception as e:
                logger.error(f"[FETCH_VIDEO_SEGMENT] Failed to send to widget: {e}", exc_info=True)
                session.active_playlist = None
                session.metadata.pop("awaiting_initial_playlist_narration", None)
                duration_ms = int((time.time() - start_time) * 1000)
                if conversation_trace:
                    trace_inputs = (
                        {"segment_ids": ids_to_fetch}
                        if is_multi
                        else {"segment_id": ids_to_fetch[0]}
                    )
                    trace_metadata = (
                        {"segment_ids": ids_to_fetch}
                        if is_multi
                        else {"segment_id": ids_to_fetch[0]}
                    )
                    conversation_trace.add_tool_call(
                        tool_name="fetch_video_segment",
                        inputs=trace_inputs,
                        outputs={"ok": False, "error": "websocket_send_failed"},
                        duration_ms=duration_ms,
                        success=False,
                        metadata=trace_metadata,
                    )
                await _persist_tool_call(
                    session, "fetch_video_segment", tool_call_id, arguments, None,
                    duration_ms, success=False, error_code="websocket_send_failed",
                )
                await result_callback({
                    "ok": False,
                    "error": f"Failed to display content in the widget: {str(e)}",
                })
                return

            # Build tool response for LLM
            first_segment = segments[0]

            if is_multi:
                tool_response = {
                    "ok": True,
                    "playlist": True,
                    "speakable": False,
                    "total_segments": len(segments),
                    "current_segment": {
                        "label": first_segment.get("custom_label"),
                        "content_type": first_segment.get("content_type"),
                        "tags": first_segment.get("custom_tags", []),
                        "ai_context": first_segment.get("ai_context"),
                        "playlist_group": playlist_group,
                    },
                }
            else:
                tool_response = {
                    "ok": True,
                    "widget_visible": True,
                    "speakable": True,
                    "assistant_instruction": _post_content_narration_instruction("video segment"),
                    "segment": {
                        "label": first_segment.get("custom_label"),
                        "description": first_segment.get("custom_description"),
                        "content_type": first_segment.get("content_type"),
                        "tags": first_segment.get("custom_tags", []),
                        "ai_context": first_segment.get("ai_context"),
                        "visual_description": first_segment.get("visual_description"),
                        "speech_transcript": first_segment.get("speech_transcript"),
                        "scene_text": first_segment.get("scene_text"),
                        "video_title": first_segment.get("title"),
                        "start_time_formatted": first_segment.get("start_time_formatted"),
                        "end_time_formatted": first_segment.get("end_time_formatted"),
                        "overview_position": first_segment.get("overview_position"),
                        "playlist_group": playlist_group,
                    },
                }

            # Trace tool call to Langfuse (supports both single and playlist modes)
            if conversation_trace:
                duration_ms = int((time.time() - start_time) * 1000)
                trace_inputs = (
                    {"segment_ids": ids_to_fetch}
                    if is_multi
                    else {"segment_id": ids_to_fetch[0]}
                )
                trace_outputs = {
                    "ok": True,
                    "playlist": is_multi,
                    "segment_count": len(segments),
                    "labels": [seg.get("custom_label") for seg in segments],
                }
                trace_metadata = (
                    {"segment_ids": ids_to_fetch}
                    if is_multi
                    else {"segment_id": ids_to_fetch[0]}
                )
                conversation_trace.add_tool_call(
                    tool_name="fetch_video_segment",
                    inputs=trace_inputs,
                    outputs=trace_outputs,
                    duration_ms=duration_ms,
                    success=True,
                    metadata=trace_metadata,
                )

            # Persist tool call to database
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "fetch_video_segment", tool_call_id, arguments, sent_widget_message,
                duration_ms, success=True,
            )

            if is_multi:
                await result_callback(
                    tool_response,
                    properties=FunctionCallResultProperties(run_llm=False),
                )
            else:
                await result_callback(tool_response)

        except Exception as exc:
            logger.exception(f"[FETCH_VIDEO_SEGMENT] Failed: {exc}")
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "fetch_video_segment", tool_call_id, arguments, None,
                duration_ms, success=False, error_code="fetch_failed",
            )
            await result_callback({"ok": False, "error": f"Failed to fetch segment: {exc}"})

    return _fetch_video_segment_handler


def create_show_documentation_handler(
    session: PhoneCallSession,
    websocket: Any,
    conversation_trace: Optional["ConversationTrace"] = None,
) -> Callable:
    """
    Create a handler for the show_documentation tool.

    Displays API documentation pages to the user in the widget.

    Args:
        session: The phone call session.
        websocket: The WebSocket connection to send messages to the widget.
        conversation_trace: Optional Langfuse conversation trace for unified tracing.

    Returns:
        Handler function for show_documentation.
    """
    async def _show_documentation_handler(params: FunctionCallParams) -> None:
        tool_call_id = params.tool_call_id
        arguments = dict(params.arguments or {})
        result_callback = params.result_callback
        start_time = time.time()
        logger.info(
            "[SHOW_DOCUMENTATION] show_documentation tool invoked (call_id=%s, tool_call_id=%s, args=%s)",
            session.call_id,
            tool_call_id,
            arguments,
        )

        # Extract parameters
        page_path = (arguments or {}).get("page_path", "").strip()
        section = (arguments or {}).get("section", "").strip()

        # Validate page_path
        if not page_path:
            logger.error("[SHOW_DOCUMENTATION] Missing page_path parameter")
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "show_documentation", tool_call_id, arguments, None,
                duration_ms, success=False, error_code="missing_page_path",
            )
            await result_callback({
                "ok": False,
                "error": "page_path parameter is required"
            })
            return

        try:
            # Get organization ID from session
            org_id = (
                session.metadata.get("organization_id")
                or session.metadata.get("org_id")
                or session.metadata.get("organizationId")
                or session.organization_id
            )

            if not org_id:
                logger.error("[SHOW_DOCUMENTATION] No organization_id in session")
                duration_ms = int((time.time() - start_time) * 1000)
                await _persist_tool_call(
                    session, "show_documentation", tool_call_id, arguments, None,
                    duration_ms, success=False, error_code="missing_organization_id",
                )
                await result_callback({
                    "ok": False,
                    "error": "Organization ID not found in session"
                })
                return

            try:
                from uuid import UUID
                org_uuid = UUID(str(org_id))
            except (ValueError, TypeError):
                logger.error(f"[SHOW_DOCUMENTATION] Invalid organization_id format: {org_id}")
                duration_ms = int((time.time() - start_time) * 1000)
                await _persist_tool_call(
                    session, "show_documentation", tool_call_id, arguments, None,
                    duration_ms, success=False, error_code="invalid_organization_id",
                )
                await result_callback({
                    "ok": False,
                    "error": "Invalid organization ID format"
                })
                return

            # Query database for documentation page
            from db.postgres.postgres_session import get_postgres_session
            from db.repositories.documentation_page_repository import DocumentationPageRepository

            async with get_postgres_session() as db:
                page_repo = DocumentationPageRepository(db)
                page = await page_repo.find_by_path(org_uuid, page_path)

            if not page:
                logger.warning(f"[SHOW_DOCUMENTATION] Page not found: {page_path} for org {org_uuid}")

                # Get available pages to help the LLM
                async with get_postgres_session() as db:
                    page_repo = DocumentationPageRepository(db)
                    all_pages = await page_repo.get_by_organization_id(org_uuid)
                    available_paths = [p.path for p in all_pages[:10]]  # Show first 10

                duration_ms = int((time.time() - start_time) * 1000)
                await _persist_tool_call(
                    session, "show_documentation", tool_call_id, arguments, None,
                    duration_ms, success=False, error_code="page_not_found",
                )
                await result_callback({
                    "ok": False,
                    "error": f"Documentation page '{page_path}' not found. Available pages: {', '.join(available_paths[:5])}..." if available_paths else "No documentation pages found for this organization"
                })
                return

            # Build URL with section anchor if provided
            doc_url = page.url
            if section:
                doc_url = f"{doc_url}#{section}"

            # Get content
            page_content = page.content or ""

            # Build proxy URL for iframe embedding (bypasses CSP)
            from urllib.parse import quote
            proxy_url = f"/api/documentation/proxy?url={quote(doc_url, safe='')}&organization_id={org_uuid}"

            # Send documentation message to widget
            doc_message = {
                "type": "api_documentation",
                "title": page.title,
                "description": page.description or "",
                "category": page.category or "",
                "section": section or "",
                "page_path": page.path,
                "doc_url": doc_url,  # Direct link for "View full docs"
                "proxy_url": proxy_url,  # For iframe embedding (bypasses CSP)
            }

            await websocket.send_json(doc_message)
            logger.info(
                f"[SHOW_DOCUMENTATION] Sent documentation to widget: {page.title} (url={doc_url})"
            )

            # Trace tool call to Langfuse
            if conversation_trace:
                duration_ms = int((time.time() - start_time) * 1000)
                conversation_trace.add_tool_call(
                    tool_name="show_documentation",
                    inputs={"page_path": page_path, "section": section},
                    outputs={"page_title": page.title, "ok": True},
                    duration_ms=duration_ms,
                    success=True,
                    metadata={"page_path": page.path},
                )

            # Persist tool call to database
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "show_documentation", tool_call_id, arguments, doc_message,
                duration_ms, success=True,
            )

            await result_callback({
                "ok": True,
                "widget_visible": True,
                "speakable": True,
                "assistant_instruction": _post_content_narration_instruction("documentation"),
                "page_title": page.title,
                "page_url": doc_url,
                "page_path": page.path,
                "description": page.description or "",
                "content": page_content,
                "word_count": page.word_count or 0,
            })
            logger.info(
                f"[SHOW_DOCUMENTATION] Tool completed successfully (database-backed) - "
                f"returned {len(page_content)} chars to LLM"
            )

        except Exception as e:
            logger.error(f"[SHOW_DOCUMENTATION] Failed to show documentation: {e}", exc_info=True)
            duration_ms = int((time.time() - start_time) * 1000)
            await _persist_tool_call(
                session, "show_documentation", tool_call_id, arguments, None,
                duration_ms, success=False, error_code="show_documentation_failed",
            )
            await result_callback({
                "ok": False,
                "error": f"Failed to show documentation: {str(e)}",
            })
            return

    return _show_documentation_handler
