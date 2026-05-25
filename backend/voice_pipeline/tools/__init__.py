"""
Tools module for phone agent.

This module contains tool definitions and handlers for the Gemini Live agent.
"""

from .tool_definitions import (
    get_replay_video_tool,
    get_show_presentation_slide_tool,
    get_schedule_meeting_tool,
    get_memory_lookup_tool,
    get_fetch_video_segment_tool,
    get_show_documentation_tool,
    get_all_tools,
)

from .tool_handlers import (
    create_replay_video_handler,
    create_show_presentation_slide_handler,
    create_schedule_meeting_handler,
    create_fetch_video_segment_handler,
    create_show_documentation_handler,
)

__all__ = [
    # Tool definitions
    "get_replay_video_tool",
    "get_show_presentation_slide_tool",
    "get_schedule_meeting_tool",
    "get_memory_lookup_tool",
    "get_fetch_video_segment_tool",
    "get_show_documentation_tool",
    "get_all_tools",
    # Tool handlers
    "create_replay_video_handler",
    "create_show_presentation_slide_handler",
    "create_schedule_meeting_handler",
    "create_fetch_video_segment_handler",
    "create_show_documentation_handler",
]
