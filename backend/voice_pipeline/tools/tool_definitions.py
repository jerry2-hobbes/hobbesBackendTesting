"""
Tool definitions for the phone agent.

This module contains the tool schemas/definitions that are passed to the Gemini API.
"""

from typing import Dict, List, Any, Optional

from voice_pipeline.conversation_control import (
    CONVERSATION_CONTROL_MODE_DIRECTIVE,
    CONVERSATION_CONTROL_MODE_EXPLORATORY,
    DEFAULT_CONVERSATION_CONTROL_MODE,
    normalize_conversation_control_mode,
)


def get_replay_video_tool() -> Dict[str, Any]:
    """
    Get the replay_video tool definition.

    Returns:
        Tool schema dictionary for replay_video.
    """
    return {
        "name": "replay_video",
        "description": (
            "Replay a previously shown video from conversation history by searching for it. "
            "Use when user wants to see a video again: 'show that again', 'can I see dark mode again', "
            "'replay the contacts feature', 'show me that last feature again'. "
            "\n\n🎯 HOW IT WORKS:"
            "\n- Searches through videos you've already shown in this conversation"
            "\n- Matches query against video labels, descriptions, tags, and content"
            "\n- If no query provided or no match found, shows most recent video"
            "\n\n📍 WHEN TO USE:"
            "\n- 'show that again' → no query needed (shows most recent)"
            "\n- 'show me dark mode again' → query: 'dark mode'"
            "\n- 'replay the contacts feature' → query: 'contacts'"
            "\n- 'the video about integrations' → query: 'integrations'"
            "\n\n⚠️ WHEN NOT TO USE:"
            "\nIf user asks for a video you HAVEN'T shown yet (e.g., first time asking about a feature), "
            "use fetch_video_segment instead to search the full catalog."
            "\n\n💡 CRITICAL: DO NOT announce before calling this tool. "
            "Just call it directly, then describe what they're seeing."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": "Optional search query to find specific video in history (e.g., 'dark mode', 'contacts'). If omitted, shows most recent video.",
                },
            },
            "required": [],
        },
    }


def get_show_presentation_slide_tool() -> Dict[str, Any]:
    """
    Get the show_presentation_slide tool definition.

    Returns:
        Tool schema dictionary for show_presentation_slide.
    """
    return {
        "name": "show_presentation_slide",
        "description": (
            "Your go-to tool for visual explanations, especially in the first 3 minutes. "
            "Use slides to show the BIG PICTURE: platform overview, pricing tiers, "
            "ROI, or company credibility. "
            "\n\nSlides are perfect for WHAT questions (what is Hobbes, what does it cost, "
            "what's included) while videos are for HOW questions (how to use features). "
            "\n\n💡 CRITICAL: DO NOT announce before calling this tool. "
            "Just call it directly, then guide their attention through what's on screen. "
            "\n\nWhile displaying: Guide their attention ('Notice on the left...', "
            "'The key thing here is...') and connect to their specific needs."
            "\n\n📚 MULTIPLE DECKS: If the system prompt lists more than one deck under "
            "'## SALES PRESENTATION DECKS', pass the matching `deck_title` so the right "
            "deck's slide is selected. Use the exact title shown in the deck header "
            "(including any disambiguation suffix like '(2)')."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "slide_number": {
                    "type": "INTEGER",
                    "description": "The slide number to display (1-indexed, based on slide information in system prompt)",
                },
                "context": {
                    "type": "STRING",
                    "description": "Brief explanation of why you're showing this slide (e.g., 'Here is our pricing breakdown')",
                },
                "deck_title": {
                    "type": "STRING",
                    "description": (
                        "The deck title exactly as it appears in the system prompt's "
                        "'### Deck: \"<title>\"' header. Required when multiple decks "
                        "are active; optional when only one deck is active."
                    ),
                },
            },
            "required": ["slide_number", "context"],
        },
    }


def get_schedule_meeting_tool(
    conversation_control_mode: str = DEFAULT_CONVERSATION_CONTROL_MODE,
) -> Dict[str, Any]:
    """
    Get the schedule_meeting tool definition.

    Returns:
        Tool schema dictionary for schedule_meeting.
    """
    mode = normalize_conversation_control_mode(conversation_control_mode)
    if mode == CONVERSATION_CONTROL_MODE_EXPLORATORY:
        workflow = (
            "1. If they explicitly ask to book, call this tool directly. "
            "2. If interest is genuine but booking intent is still soft, offer scheduling as an option with one brief question. "
            "3. If they provide a different email, call this tool with that email parameter. "
            "4. If no email is known, you may still book and let the calendar collect it. "
            "\n\nDo not confirm an already known email before booking. Keep the handoff helpful and low-pressure."
        )
    elif mode == CONVERSATION_CONTROL_MODE_DIRECTIVE:
        workflow = (
            "1. If they already show clear buying intent or explicitly ask to book, call this tool directly. "
            "2. If they are asking decision-stage questions about pricing, fit, rollout, or next steps, move proactively toward booking with at most one brief confirmation. "
            "3. If they provide a different email, call this tool with that email parameter. "
            "4. If no email is known, you may still book and let the calendar collect it. "
            "\n\nDo not confirm an already known email before booking. Be confident, but not pushy."
        )
    else:
        workflow = (
            "1. If they already show clear buying intent or explicitly ask to book, call this tool directly. "
            "2. If intent is still unclear, ask one brief confirming question before booking. "
            "3. If they provide a different email, call this tool with that email parameter. "
            "4. If no email is known, you may still book and let the calendar collect it. "
            "\n\nDo not confirm an already known email before booking. Be helpful, not pushy."
        )

    return {
        "name": "schedule_meeting",
        "description": (
            "Book a personalized demo or consultation when the user shows genuine interest. "
            "Use when they: ask for a demo, want to talk pricing, need custom setup help, "
            "say things like 'this looks great' or 'we need this', or want to involve their team. "
            "\n\nWORKFLOW: "
            + workflow
            + " Only offer when it genuinely helps them."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "email": {
                    "type": "STRING",
                    "description": "User's email address - ONLY provide if user gave a different email than what you showed them. Otherwise omit and it will auto-populate from session.",
                },
                "name": {
                    "type": "STRING",
                    "description": "User's name (optional, if they mentioned it during conversation)",
                },
            },
            "required": [],
        },
    }


def get_memory_lookup_tool() -> Dict[str, Any]:
    """
    Get the memory_lookup tool definition (currently disabled).

    Returns:
        Tool schema dictionary for memory_lookup.
    """
    return {
        "name": "memory_lookup",
        "description": (
            "Retrieve specialized information on Hobbes that may not be in videos. "
            "Use this only when you need specific details not available in video content, "
            "or when the user asks highly technical questions. "
            "Examples: 'What's the engagement volume pricing?', 'Does Hobbes integrate with Salesforce?', "
            "'What are the exact pricing tiers?'"
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": "The search query for retrieving knowledge (e.g., 'pricing plans', 'API limits', 'Salesforce integration')",
                },
            },
            "required": ["query"],
        },
    }


def get_fetch_video_segment_tool(
    conversation_control_mode: str = DEFAULT_CONVERSATION_CONTROL_MODE,
) -> Dict[str, Any]:
    """
    Get the fetch_video_segment tool definition.

    Direct fetch of a specific video segment by ref, or multiple segments as a playlist.

    Returns:
        Tool schema dictionary for fetch_video_segment.
    """
    mode = normalize_conversation_control_mode(conversation_control_mode)
    if mode == CONVERSATION_CONTROL_MODE_EXPLORATORY:
        post_tool_guidance = (
            "Guide them through what they're seeing, tie it to the user's pain point, and offer one relevant next path. "
            "Permission-seeking follow-ups are acceptable when moving between adjacent proof points."
        )
    elif mode == CONVERSATION_CONTROL_MODE_DIRECTIVE:
        post_tool_guidance = (
            "Guide them through what they're seeing, tie it to the user's pain point, and lead directly into the next most relevant proof point. "
            "Do not default to permission-seeking follow-ups like 'Want to see...?' unless there is a real branch choice."
        )
    else:
        post_tool_guidance = (
            "Guide them through what they're seeing, tie it to the user's pain point, and lead into the next most relevant proof point. "
            "Do not default to permission-seeking follow-ups like 'Want to see...?' unless there is a real branch choice."
        )

    return {
        "name": "fetch_video_segment",
        "description": (
            "⭐ YOUR PRIMARY TOOL for all video demonstrations! ⭐ "
            "\n\nInstantly fetch and show a specific segment using its exact segment_ref from the 'Available Video Segments' catalog. "
            "You have the COMPLETE catalog with labels, tags, descriptions, and AI context for ALL available segments. "
            "This is your ONLY way to show videos - there is no search function. "
            "\n\n🎯 HOW TO USE: "
            "\n- User asks 'show me X' → Check catalog for matching labels/tags/descriptions → Use that segment_ref"
            "\n- For a single feature: use segment_ref with ONE ref"
            "\n- For a workflow or walkthrough (2-5 steps): use segment_refs with an ARRAY of refs in order"
            "\n- If the user names TWO OR MORE concrete examples in one request (for example 'feature setup and reporting'), make ONE tool call with segment_refs containing both refs in order"
            "\n- Treat conjunction asks like 'X and Y', 'X and also Y', 'X plus Y', or 'X as well as Y' as a forced segment_refs playlist call, never as two separate single fetches"
            "\n- If the user asks for a broad theme, overview, customer journey, or end-to-end story (for example 'show me the full workflow' or 'show me the integrations flow'), prefer ONE segment_refs call with the 2-4 most relevant segments"
            "\n- Never make back-to-back fetch_video_segment calls in the same turn to simulate a playlist; use ONE segment_refs call instead"
            "\n- If a segment is marked standalone, do NOT mix it with other videos in the same playlist"
            "\n- If the catalog is grouped into lanes, keep the entire playlist within ONE playlist_group unless the user explicitly asks to switch or compare"
            "\n\n📋 WHEN TO USE A PLAYLIST (segment_refs): "
            "\nBefore calling this tool, scan the catalog for ALL segments related to the user's topic. "
            "\nIf 2+ segments are relevant, ALWAYS use segment_refs — don't wait for the user to ask for a 'walkthrough'. "
            "\nExamples: 'show me onboarding' with 3 onboarding segments → playlist of 3. "
            "'how do integrations work?' with 2 integration segments → playlist of 2. "
            "\nBroad asks like 'show me the full workflow', 'give me the overview', or 'show me how it works' should usually become a curated 3-4 segment playlist when multiple related segments exist. "
            "\nFor broad asks, choose the most representative path through the topic. Do NOT include every matching segment just because it exists. "
            "\n- 1 segment: only ONE segment in the catalog matches the topic"
            "\n- 2-3 segments: multiple segments cover different aspects of the same topic"
            "\n- 4-5 segments: broad overviews or full product tours"
            "\n- NEVER use more than 5 segments, even for broad overviews"
            "\n\n🔒 PLAYLIST LOCK: After calling with segment_refs (multiple), do NOT call this tool again "
            "until the playlist finishes. You will receive dedicated narration instructions for each "
            "subsequent segment — narrate ONLY that segment when prompted. "
            "\n\n💡 CRITICAL: DO NOT announce that you're about to show a video before calling this tool. "
            "Just call the tool directly without any preamble like 'Let me show you' or 'Here's how that works'. "
            "The tool will handle the transition automatically. "
            "\n\n✅ AFTER the tool returns: Describe what's on screen based on the tool response. "
            + post_tool_guidance
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "segment_ref": {
                    "type": "STRING",
                    "description": "A single segment ref from the catalog. Use this OR segment_refs, not both.",
                },
                "segment_refs": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "Array of segment refs for a multi-segment playlist (2-5 items, in order). Use this OR segment_ref, not both.",
                },
                "segment_id": {
                    "type": "STRING",
                    "description": "Deprecated compatibility field. Use only if a segment ref is unavailable.",
                },
                "segment_ids": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "Deprecated compatibility field. Use only if segment refs are unavailable.",
                },
            },
            "required": [],
        },
    }


def get_show_documentation_tool() -> Dict[str, Any]:
    """
    Get the show_documentation tool definition.

    Shows API documentation pages to the user in an embedded iframe.

    Returns:
        Tool schema dictionary for show_documentation.
    """
    return {
        "name": "show_documentation",
        "description": (
            "Display API documentation to the user when they ask questions about the API, integrations, "
            "technical implementation, or need detailed reference material. "
            "\n\nUse this when users: "
            "\n- Ask 'how do I...' questions about API usage"
            "\n- Request information about authentication, endpoints, or parameters"
            "\n- Need code examples or technical specifications"
            "\n- Want to read detailed documentation themselves"
            "\n\nYou have access to a catalog of available documentation pages. "
            "Match the user's question to the most relevant page path. "
            "\n\n💡 REQUIRED WORKFLOW: "
            "\n1. Call this tool to display the documentation"
            "\n2. IMPORTANT: After the tool returns, you MUST ALWAYS speak to explain what you showed! "
            "Say something like: 'I've pulled up the [Page Title] documentation for you. [Brief 1-sentence summary of what it covers]. Let me know if you have any questions!'"
            "\n\n⚠️ CRITICAL: Never call this tool without speaking afterward. The user cannot see the docs until you tell them it's there."
            "\n\n✅ The documentation will appear in the widget where they can scroll and read in detail while continuing the conversation."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "page_path": {
                    "type": "STRING",
                    "description": "The documentation page path to show (e.g., 'core/introduction', 'api-reference/search', 'guides/rag-integration'). Must match available pages from the documentation catalog.",
                },
                "section": {
                    "type": "STRING",
                    "description": "Optional: Specific section anchor within the page to scroll to (e.g., 'authentication', 'rate-limits').",
                },
            },
            "required": ["page_path"],
        },
    }


def get_all_tools(
    include_schedule_meeting: bool = True,
    include_memory_lookup: bool = False,
    include_video_tools: bool = True,
    include_slides: bool = True,
    include_documentation: bool = True,
    conversation_control_mode: str = DEFAULT_CONVERSATION_CONTROL_MODE,
) -> List[Dict[str, Any]]:
    """
    Get all tool definitions based on configuration.

    Args:
        include_schedule_meeting: Whether to include the schedule_meeting tool.
        include_memory_lookup: Whether to include the memory_lookup tool.
        include_video_tools: Whether to include video tools (fetch_video_segment, replay_video).
        include_slides: Whether to include the show_presentation_slide tool.
        include_documentation: Whether to include the show_documentation tool.

    Returns:
        List of tool schema dictionaries.
    """
    tools = []

    if include_video_tools:
        tools.append(get_fetch_video_segment_tool(conversation_control_mode=conversation_control_mode))
        tools.append(get_replay_video_tool())

    if include_slides:
        tools.append(get_show_presentation_slide_tool())

    if include_schedule_meeting:
        tools.append(get_schedule_meeting_tool(conversation_control_mode=conversation_control_mode))

    if include_memory_lookup:
        tools.append(get_memory_lookup_tool())

    if include_documentation:
        tools.append(get_show_documentation_tool())

    return tools
