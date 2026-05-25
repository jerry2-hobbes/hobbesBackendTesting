"""
Tool handlers for the phone agent.

This module contains the handler implementations for tools that are executed
when the Gemini agent calls them.
"""

import datetime as dt
from typing import Any, Callable, Dict, Optional
from loguru import logger

from voice_pipeline.content_variants import (
    resolve_segment_playlist_group,
    resolve_segment_playlist_policy,
    set_session_playlist_group,
)
from voice_pipeline.core.models import PhoneCallSession
from voice_pipeline.config import phone_config
from voice_pipeline.services.search.local_video_search_service import LocalVideoSearchService


def create_replay_video_handler(
    session: PhoneCallSession,
    websocket: Any,
) -> Callable:
    """
    Create a handler for the replay_video tool.

    Args:
        session: The phone call session.
        websocket: The WebSocket connection to send messages to the widget.

    Returns:
        Handler function for replay_video.
    """
    async def _replay_video_handler(
        function_name,
        tool_call_id,
        arguments,
        llm,
        context,
        result_callback,
    ):
        logger.info(
            "[VIDEO_REPLAY] replay_video tool invoked (call_id=%s, tool_call_id=%s, args=%s)",
            session.call_id,
            tool_call_id,
            arguments,
        )

        # Extract query parameter (optional)
        query = (arguments or {}).get("query", "").lower().strip()

        # Check if any videos have been shown
        if not session.video_history:
            logger.info("[VIDEO_REPLAY] No videos in history yet")
            await result_callback({
                "ok": False,
                "error": "No videos have been shown yet in this conversation. Please search for a video first using search_product_videos.",
            })
            return

        # Find matching video from history
        matched_entry = None

        if not query:
            # No query = replay most recent video
            matched_entry = session.video_history[-1]
            logger.info("[VIDEO_REPLAY] Replaying most recent video (no query provided)")
        else:
            # Search history for matching video (newest first)
            logger.info(f"[VIDEO_REPLAY] Searching history for query: {query}")
            for entry in reversed(session.video_history):
                segment = entry["segment"]

                # Match against description, title, filename, and original query
                # Helper to convert values to strings (handles lists, None, etc.)
                def to_str(val):
                    if val is None:
                        return ""
                    if isinstance(val, list):
                        return " ".join(str(v) for v in val)
                    return str(val)

                searchable_text = " ".join([
                    to_str(segment.get("visual_description", "")),
                    to_str(segment.get("title", "")),
                    to_str(segment.get("filename", "")),
                    to_str(segment.get("speech_transcript", "")),
                    to_str(entry.get("user_query", "")),
                ]).lower()

                if query in searchable_text:
                    matched_entry = entry
                    logger.info(f"[VIDEO_REPLAY] Found match: {segment.get('filename')}")
                    break

            # No match found, use most recent
            if not matched_entry:
                matched_entry = session.video_history[-1]
                logger.info(f"[VIDEO_REPLAY] No match for '{query}', using most recent")

        # Extract segment from matched entry
        segment = matched_entry["segment"]
        playback_start = segment.get("playback_start_time", segment.get("start_time", 0))
        playback_end = segment.get("playback_end_time", segment.get("end_time", 0))

        # Re-send video/DOM segment to widget (same format as fetch)
        try:
            # Check if segment has DOM recording data (rrweb recording instead of video)
            custom_metadata = segment.get('custom_metadata', {})
            dom_recording = custom_metadata.get('dom_recording') if custom_metadata else None

            if dom_recording and dom_recording.get('storage_url'):
                # Send DOM segment message for rrweb playback
                # Use start_offset from DOM slice (time from FullSnapshot to segment start)
                # rather than absolute start_time, since the slice's timestamps are normalized to 0
                dom_start = dom_recording.get('start_offset', segment.get('start_time', 0))
                dom_message = {
                    "type": "dom_segment",
                    "query": matched_entry.get("user_query", "replay"),
                    "dom_recording_url": dom_recording.get('storage_url'),
                    "audio_url": dom_recording.get('audio_url'),
                    "start_time": dom_start,
                    "end_time": segment.get('end_time', 0),
                    "segment_start_time": segment.get('start_time', 0),
                    "filename": segment.get('filename', ''),
                    "visual_description": segment.get('visual_description', ''),
                    "speech_transcript": segment.get('speech_transcript', ''),
                    "thumbnail_url": segment.get('thumbnail_url', ''),
                    "custom_label": segment.get('custom_label'),
                    "custom_description": segment.get('custom_description'),
                }
                await websocket.send_json(dom_message)
                logger.info(
                    f"[VIDEO_REPLAY] Replayed DOM segment: {segment.get('filename')} "
                    f"({segment.get('start_time', 0):.1f}s-{segment.get('end_time', 0):.1f}s)"
                )
            else:
                # Send regular video segment message
                video_message = {
                    "type": "video_segment",
                    "query": matched_entry.get("user_query", "replay"),
                    "video_url": segment.get('media_url', ''),
                    "start_time": playback_start,
                    "end_time": playback_end,
                    "filename": segment.get('filename', ''),
                    "relevance_score": segment.get('relevance_score', 0),
                    "visual_description": segment.get('visual_description', ''),
                    "speech_transcript": segment.get('speech_transcript', ''),
                    "thumbnail_url": segment.get('thumbnail_url', ''),
                }
                await websocket.send_json(video_message)
                logger.info(
                    f"[VIDEO_REPLAY] Replayed video: {segment.get('filename')} "
                    f"({playback_start:.1f}s-{playback_end:.1f}s)"
                )
        except Exception as e:
            logger.error(f"[VIDEO_REPLAY] Failed to send video to widget: {e}", exc_info=True)
            await result_callback({
                "ok": False,
                "error": f"Failed to replay video: {str(e)}",
            })
            return

        # Return success to agent with video details
        tool_response = {
            "ok": True,
            "filename": segment.get("filename", ""),
            "description": segment.get("visual_description", ""),
            "start_time_formatted": segment.get("start_time_formatted", ""),
            "end_time_formatted": segment.get("end_time_formatted", ""),
            "message": "Content ready for narration",
        }

        await result_callback(tool_response)
        logger.info("[VIDEO_REPLAY] Tool completed successfully")

    return _replay_video_handler


def create_show_presentation_slide_handler(
    session: PhoneCallSession,
    websocket: Any,
) -> Callable:
    """
    Create a handler for the show_presentation_slide tool.

    Args:
        session: The phone call session.
        websocket: The WebSocket connection to send messages to the widget.

    Returns:
        Handler function for show_presentation_slide.
    """
    async def _show_presentation_slide_handler(
        function_name,
        tool_call_id,
        arguments,
        llm,
        context,
        result_callback,
    ):
        logger.info(
            "[PRESENTATION_SLIDE] show_presentation_slide tool invoked (call_id={}, tool_call_id={}, args={})",
            session.call_id,
            tool_call_id,
            arguments,
        )

        from voice_pipeline.services.sales_agent.slide_resolution import (
            resolve_slide_for_tool_call,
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
            await result_callback({
                "ok": False,
                "error": f"Failed to send slide: {str(e)}"
            })
            return

        # Return success to agent, echoing deck context for observability.
        tool_response = {
            "ok": True,
            "slide_number": target_slide.slide_number,
            "title": target_slide.title,
            "content_summary": target_slide.content_summary,
            "total_slides": len(session.presentation_slides),
            "deck_title": resolution.deck_title,
            "deck_id": str(resolution.deck_id) if resolution.deck_id else None,
            "playlist_group": getattr(target_slide, "playlist_group", None),
            "message": "Content ready for narration",
        }

        await result_callback(tool_response)
        logger.info("[PRESENTATION_SLIDE] Tool completed successfully")

    return _show_presentation_slide_handler


def create_schedule_meeting_handler(
    session: PhoneCallSession,
    websocket: Any,
) -> Callable:
    """
    Create a handler for the schedule_meeting tool.

    Args:
        session: The phone call session.
        websocket: The WebSocket connection to send messages to the widget.

    Returns:
        Handler function for schedule_meeting.
    """
    async def _schedule_meeting_handler(
        function_name,
        tool_call_id,
        arguments,
        llm,
        context,
        result_callback,
    ):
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

            # Return success to agent
            tool_response = {
                "ok": True,
                "message": (
                    "Calendar booking interface has been displayed to the user. "
                    "They can now select a time that works for them."
                ),
            }

            await result_callback(tool_response)
            logger.info("[CALENDAR_BOOKING] Tool completed successfully")

        except Exception as e:
            logger.error(f"[CALENDAR_BOOKING] Failed to send calendar to widget: {e}", exc_info=True)
            await result_callback({
                "ok": False,
                "error": f"Failed to display calendar: {str(e)}",
            })

    return _schedule_meeting_handler


def create_fetch_video_segment_handler(
    session: PhoneCallSession,
    websocket: Any,
) -> Callable:
    """
    Create a handler for the fetch_video_segment tool.

    Direct fetch of a specific segment by ID from the catalog.

    Args:
        session: The phone call session.
        websocket: The WebSocket connection to send messages to the widget.

    Returns:
        Handler function for fetch_video_segment.
    """
    async def _fetch_video_segment_handler(
        function_name,
        tool_call_id,
        arguments,
        llm,
        context,
        result_callback,
    ):
        segment_id = (arguments or {}).get("segment_id")

        logger.info(
            "[FETCH_VIDEO_SEGMENT] fetch_video_segment tool invoked (call_id=%s, segment_id=%s)",
            session.call_id,
            segment_id,
        )

        if not segment_id:
            logger.warning("[FETCH_VIDEO_SEGMENT] segment_id not provided")
            await result_callback({
                "ok": False,
                "error": "segment_id is required",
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
            await result_callback({
                "ok": False,
                "error": "organization_id missing; cannot fetch video",
            })
            return

        try:
            from uuid import UUID

            # Convert org_id to UUID
            try:
                org_uuid = UUID(str(org_id))
            except ValueError:
                logger.error(f"[FETCH_VIDEO_SEGMENT] Invalid organization_id format: {org_id}")
                await result_callback({"ok": False, "error": "Invalid organization ID format"})
                return

            # Initialize local video search service
            video_search_service = LocalVideoSearchService()

            # Direct fetch by segment_id
            logger.info(f"[FETCH_VIDEO_SEGMENT] Fetching segment: {segment_id}")

            segment_data = await video_search_service.get_segment_by_id(
                segment_id=segment_id,
                organization_id=org_uuid,
            )

            if not segment_data:
                logger.error(
                    f"[FETCH_VIDEO_SEGMENT] Segment {segment_id} not found for org {org_uuid}"
                )
                await result_callback({
                    "ok": False,
                    "error": "Segment not found in catalog",
                })
                return

            # Build segment object with all available metadata
            segment = {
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

            playlist_group = resolve_segment_playlist_group(segment_data)
            if playlist_group:
                set_session_playlist_group(session, playlist_group)

            logger.info(f"[FETCH_VIDEO_SEGMENT] Successfully fetched segment {segment_id}")

            # Send to widget
            try:
                # Check if segment has DOM recording data (rrweb recording instead of video)
                custom_metadata = segment_data.get('custom_metadata', {})
                dom_recording = custom_metadata.get('dom_recording') if custom_metadata else None

                if dom_recording and dom_recording.get('storage_url'):
                    # Send DOM segment message for rrweb playback
                    dom_start = dom_recording.get('start_offset', segment.get('start_time', 0))
                    dom_message = {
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
                        "playlist_group": playlist_group,
                        "playlist_policy": resolve_segment_playlist_policy(segment_data),
                    }
                    await websocket.send_json(dom_message)
                    logger.info(
                        f"[FETCH_VIDEO_SEGMENT] Sent DOM segment to widget: "
                        f"{segment.get('start_time', 0):.1f}s-{segment.get('end_time', 0):.1f}s"
                    )
                else:
                    # Send regular video segment message
                    playback_start = segment.get('playback_start_time', segment.get('start_time', 0))
                    playback_end = segment.get('playback_end_time', segment.get('end_time', 0))
                    video_message = {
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
                        "playlist_group": playlist_group,
                        "playlist_policy": resolve_segment_playlist_policy(segment_data),
                    }
                    await websocket.send_json(video_message)
                    logger.info(
                        f"[FETCH_VIDEO_SEGMENT] Sent video segment to widget: "
                        f"{playback_start:.1f}s-{playback_end:.1f}s"
                    )

                # Track in session history
                session.video_history.append({
                    "shown_at": dt.datetime.now(dt.timezone.utc),
                    "segment_id": segment_id,
                    "segment": segment,
                })

            except Exception as e:
                logger.error(f"[FETCH_VIDEO_SEGMENT] Failed to send to widget: {e}", exc_info=True)

            # Build tool response with all metadata for LLM context
            tool_response = {
                "ok": True,
                "segment": {
                    "label": segment.get("custom_label"),
                    "description": segment.get("custom_description"),
                    "content_type": segment.get("content_type"),
                    "tags": segment.get("custom_tags", []),
                    "ai_context": segment.get("ai_context"),
                    "visual_description": segment.get("visual_description"),
                    "speech_transcript": segment.get("speech_transcript"),
                    "scene_text": segment.get("scene_text"),
                    "video_title": segment.get("title"),
                    "start_time_formatted": segment.get("start_time_formatted"),
                    "end_time_formatted": segment.get("end_time_formatted"),
                    "overview_position": segment.get("overview_position"),
                    "playlist_group": playlist_group,
                    "playlist_policy": resolve_segment_playlist_policy(segment_data),
                },
            }

            await result_callback(tool_response)
            logger.info(f"[FETCH_VIDEO_SEGMENT] Tool completed for segment {segment_id}")

        except Exception as exc:
            logger.exception(f"[FETCH_VIDEO_SEGMENT] Failed: {exc}")
            await result_callback({"ok": False, "error": f"Failed to fetch segment: {exc}"})

    return _fetch_video_segment_handler


def create_show_documentation_handler(
    session: PhoneCallSession,
    websocket: Any,
) -> Callable:
    """
    Create a handler for the show_documentation tool.

    Displays API documentation pages to the user in the widget.

    Args:
        session: The phone call session.
        websocket: The WebSocket connection to send messages to the widget.

    Returns:
        Handler function for show_documentation.
    """
    async def _show_documentation_handler(
        function_name,
        tool_call_id,
        arguments,
        llm,
        context,
        result_callback,
    ):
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
                    available_paths = [p.path for p in all_pages[:10]]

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
                "doc_url": doc_url,
                "proxy_url": proxy_url,
            }

            await websocket.send_json(doc_message)
            logger.info(
                f"[SHOW_DOCUMENTATION] Sent documentation to widget: {page.title} (url={doc_url})"
            )

            # Return success to agent WITH FULL CONTENT
            await result_callback({
                "ok": True,
                "page_title": page.title,
                "page_url": doc_url,
                "page_path": page.path,
                "description": page.description or "",
                "content": page_content,
                "word_count": page.word_count or 0,
                "message": f"SUCCESS: '{page.title}' documentation is now visible in the widget. NOW YOU MUST SPEAK to tell the user what you showed them and briefly summarize the key points from the content above.",
            })
            logger.info(
                f"[SHOW_DOCUMENTATION] Tool completed successfully (database-backed) - "
                f"returned {len(page_content)} chars to LLM"
            )

        except Exception as e:
            logger.error(f"[SHOW_DOCUMENTATION] Failed to show documentation: {e}", exc_info=True)
            await result_callback({
                "ok": False,
                "error": f"Failed to show documentation: {str(e)}",
            })
            return

    return _show_documentation_handler
