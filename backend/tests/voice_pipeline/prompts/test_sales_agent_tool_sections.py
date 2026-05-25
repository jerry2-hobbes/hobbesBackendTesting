from voice_pipeline.prompts.sales_agent_prompt import (
    PromptConfig,
    build_complete_tool_instructions,
    get_error_recovery,
    get_overview_tour_section,
    get_tool_disambiguation_rules,
    get_tool_trigger_conditions,
    get_tool_usage_instructions,
)
from voice_pipeline.tools.tool_definitions import (
    get_fetch_video_segment_tool,
    get_schedule_meeting_tool,
)


def test_tool_disambiguation_rules_match_runtime_tools():
    text = get_tool_disambiguation_rules(include_schedule_meeting=False)

    assert "show_documentation(page_path, section)" in text
    assert "schedule_meeting(email, name)" in text
    assert "memory_lookup(" not in text


def test_tool_trigger_conditions_remove_memory_lookup():
    text = get_tool_trigger_conditions()

    assert "show_documentation:" in text
    assert "memory_lookup:" not in text


def test_tool_usage_instructions_always_include_schedule_meeting():
    text = get_tool_usage_instructions(include_schedule_meeting=False)

    assert "SCHEDULE MEETING:" in text


def test_tool_disambiguation_rules_can_disable_documentation():
    text = get_tool_disambiguation_rules(include_documentation=False)

    assert "show_documentation(page_path, section)" not in text
    assert "schedule_meeting(email, name)" in text


def test_tool_trigger_conditions_can_disable_documentation():
    text = get_tool_trigger_conditions(include_documentation=False)

    assert "show_documentation:" not in text


def test_tool_usage_instructions_enforce_slide_talk_style():
    text = get_tool_usage_instructions()

    assert 'Never say: "This slide shows", "On this slide", "As you can see on this slide"' in text
    assert 'Start with substance:' in text


def test_tool_usage_instructions_do_not_name_missing_medium():
    text = get_tool_usage_instructions()

    assert "Tell them you do not have content for that specific topic" not in text
    assert "Never mention what type of content you lack" in text


def test_error_recovery_does_not_name_medium():
    """Error recovery coached phrases should not say 'I don't have a video/slide'."""
    for include_video, include_slides, include_docs in [
        (True, True, True),
        (True, False, False),
        (False, True, False),
        (False, False, True),
        (False, False, False),
    ]:
        text = get_error_recovery(
            include_video_tools=include_video,
            include_slides=include_slides,
            include_documentation=include_docs,
        )
        assert "I don't have a video" not in text, f"Failed for video={include_video}, slides={include_slides}, docs={include_docs}"
        assert "I don't have a slide" not in text, f"Failed for video={include_video}, slides={include_slides}, docs={include_docs}"


def test_complete_tool_instructions_keep_section_numbers_in_order():
    text = build_complete_tool_instructions()

    examples_idx = text.index("### 5.6 EXAMPLES")
    guidance_idx = text.index("### 5.7 DETAILED TOOL GUIDANCE")
    personalize_idx = text.index("### 5.8 PERSONALIZING DEMOS")

    assert examples_idx < guidance_idx < personalize_idx


def test_overview_tour_section_separates_playlist_groups():
    text = get_overview_tour_section(
        [
            {
                "segment_id": "ops-1",
                "label": "Operations Home",
                "overview_position": 1,
                "playlist_group": "operations",
            },
            {
                "segment_id": "field-1",
                "label": "Field Home",
                "overview_position": 1,
                "playlist_group": "field-team",
            },
        ]
    )

    assert "Operations Tour" in text
    assert "Field Team Tour" in text
    assert "Do not mix segment_refs from different playlist groups in the same playlist" in text


def test_overview_tour_section_calls_for_one_playlist_call_for_multi_example_requests():
    text = get_overview_tour_section(
        [
            {
                "segment_id": "seg-1",
                "label": "Setup Overview",
                "overview_position": 1,
            },
            {
                "segment_id": "seg-2",
                "label": "Reporting Overview",
                "overview_position": 2,
            },
        ]
    )

    assert "show me setup and reporting" in text
    assert "ONE fetch_video_segment call with segment_refs" in text
    assert "Never make multiple back-to-back fetch_video_segment calls" in text


def test_overview_tour_section_treats_conjunction_asks_as_playlist_requests():
    text = get_overview_tour_section(
        [
            {
                "segment_id": "seg-1",
                "label": "Views Overview",
                "overview_position": 1,
            },
            {
                "segment_id": "seg-2",
                "label": "Integrations Overview",
                "overview_position": 2,
            },
        ]
    )

    assert "show me views and integrations" in text
    assert "show me views and also integrations" in text
    assert "never as two separate single calls" in text


def test_overview_tour_section_prefers_playlists_for_broad_thematic_asks():
    text = get_overview_tour_section(
        [
            {
                "segment_id": "seg-1",
                "label": "Demo Setup",
                "overview_position": 1,
            },
            {
                "segment_id": "seg-2",
                "label": "Live Personalization",
                "overview_position": 2,
            },
            {
                "segment_id": "seg-3",
                "label": "Follow-up Automation",
                "overview_position": 3,
            },
        ]
    )

    assert "broad thematic tour, overview, customer journey, or end-to-end flow" in text
    assert "representative path through the topic" in text
    assert "usually be 3-4 segments and must never exceed 5 segments" in text
    assert "show me the full workflow" in text
    assert "3 related workflow segments" in text


def test_fetch_video_segment_tool_description_forbids_sequential_single_calls():
    description = get_fetch_video_segment_tool()["description"]

    assert "feature setup and reporting" in description
    assert "X and Y" in description
    assert "Never make back-to-back fetch_video_segment calls in the same turn" in description


def test_fetch_video_segment_tool_description_prefers_playlists_for_broad_asks():
    description = get_fetch_video_segment_tool()["description"]

    assert "show me the full workflow" in description
    assert "prefer ONE segment_refs call with the 2-4 most relevant segments" in description
    assert "Do NOT include every matching segment just because it exists" in description
    assert "NEVER use more than 5 segments, even for broad overviews" in description


def test_tool_trigger_conditions_support_directive_next_steps() -> None:
    text = get_tool_trigger_conditions(
        PromptConfig(conversation_control_mode="directive")
    )

    assert "next I'm going to show you [specific related feature]" in text
    assert "Do not wait for confirmation" in text


def test_tool_trigger_conditions_support_exploratory_branching() -> None:
    text = get_tool_trigger_conditions(
        PromptConfig(conversation_control_mode="exploratory")
    )

    assert "I can show you [specific related feature] next if you want to keep going there." in text
    assert "Leave room for confirmation" in text


def test_fetch_video_segment_tool_description_changes_by_conversation_mode():
    exploratory = get_fetch_video_segment_tool(conversation_control_mode="exploratory")["description"]
    directive = get_fetch_video_segment_tool(conversation_control_mode="directive")["description"]

    assert "offer one relevant next path" in exploratory
    assert "Permission-seeking follow-ups are acceptable" in exploratory
    assert "lead directly into the next most relevant proof point" in directive
    assert "Do not default to permission-seeking follow-ups like 'Want to see...?'" in directive


def test_schedule_meeting_tool_description_changes_by_conversation_mode():
    balanced = get_schedule_meeting_tool()["description"]
    exploratory = get_schedule_meeting_tool(conversation_control_mode="exploratory")["description"]
    directive = get_schedule_meeting_tool(conversation_control_mode="directive")["description"]

    assert "ask one brief confirming question before booking" in balanced
    assert "offer scheduling as an option with one brief question" in exploratory
    assert "move proactively toward booking" in directive
    assert "Do not confirm an already known email before booking" in directive
