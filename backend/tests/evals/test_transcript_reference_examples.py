import json
from types import SimpleNamespace

from evaluators.transcript_generator import (
    _anthropic_retry_delay_seconds,
    _build_anthropic_system_param,
    _contains_booking_intent,
    _extract_response_text,
    _extract_tool_call_annotation,
    _generate_with_history,
    _extract_reference_examples_from_item,
    _enforce_user_turn_realism,
    _goal_prefers_booking,
    _has_malformed_tool_call_marker,
    _is_repetitive_user_turn,
    _looks_like_incomplete_sentence,
    _normalize_tool_call_dict,
    _parse_tool_call_line,
    _parse_structured_transcript_text,
    _render_reference_example_text,
    _sanitize_reference_example_text,
    _tool_call_arguments_look_valid,
    _with_eval_tool_call_instrumentation,
    TranscriptConfig,
    generate_transcript,
    format_transcript_as_text,
)


def test_render_reference_examples_from_string_list():
    raw = [
        "User: We need SOC2 details before a demo.\nAgent: Happy to share docs first.",
        "User: What CRMs do you support?\nAgent: We support major CRMs and can confirm specifics.",
    ]

    text = _render_reference_example_text(raw)

    assert "Example 1:" in text
    assert "SOC2 details before a demo" in text
    assert "Example 2:" in text
    assert "What CRMs do you support?" in text
def test_extract_response_text_reads_anthropic_text_blocks():
    response = SimpleNamespace(
        content=[
            SimpleNamespace(type="text", text="Hello "),
            SimpleNamespace(type="tool_use", text=None),
            SimpleNamespace(type="text", text="world"),
        ]
    )

    assert _extract_response_text(response) == "Hello world"


def test_build_anthropic_system_param_adds_cache_control_for_large_prompts():
    system_param = _build_anthropic_system_param("x" * 300)

    assert isinstance(system_param, list)
    assert system_param[0]["cache_control"] == {"type": "ephemeral"}


def test_anthropic_retry_delay_uses_retry_after_header():
    exc = SimpleNamespace(response=SimpleNamespace(headers={"retry-after": "7"}))

    assert _anthropic_retry_delay_seconds(exc, attempt=0, base_delay=1.0) == 7.0


def test_render_reference_examples_from_turn_dicts():
    raw = [
        {
            "turns": [
                {"role": "user", "content": "Do you integrate with Salesforce Health Cloud?"},
                {"role": "agent", "content": "We integrate with major CRMs and can confirm specifics for that setup."},
            ]
        }
    ]

    text = _render_reference_example_text(raw)

    assert "Example 1:" in text
    assert "User: Do you integrate with Salesforce Health Cloud?" in text
    assert "Agent: We integrate with major CRMs" in text


def test_extract_reference_examples_prefers_input_then_metadata():
    item = type("DatasetItem", (), {"metadata": {"reference_examples": ["metadata example"]}})()
    item_input = {"reference_examples": ["input example"]}

    text = _extract_reference_examples_from_item(item, item_input)

    assert "input example" in text
    assert "metadata example" not in text


def test_extract_reference_examples_from_metadata_fallback():
    item = type("DatasetItem", (), {"metadata": {"real_examples": ["metadata fallback"]}})()
    item_input = {}

    text = _extract_reference_examples_from_item(item, item_input)

    assert "metadata fallback" in text


def test_sanitize_reference_example_scrubs_hobbes_brand():
    cleaned = _sanitize_reference_example_text(
        "At Hobbes, we use ask the platform and mcp links like https://hobbes.ai/docs and email me at test@demo.com."
    )
    assert "Hobbes" not in cleaned
    assert "hobbes" not in cleaned.lower()
    assert "ask the platform" not in cleaned.lower()
    assert "mcp" not in cleaned.lower()
    assert "[LINK]" in cleaned
    assert "[EMAIL]" in cleaned
    assert "the platform" in cleaned
    assert "integration interface" in cleaned


def test_extract_reference_examples_uses_default_anchor_file_when_missing_item_examples(monkeypatch, tmp_path):
    anchors_path = tmp_path / "anchors.json"
    anchors_path.write_text(
        json.dumps(
            {
                "examples": [
                    "Before we schedule a demo, I need docs.",
                    "I want to understand integration effort first.",
                ]
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("EVAL_DEFAULT_USER_REALISM_ENABLED", "true")
    monkeypatch.setenv("EVAL_DEFAULT_USER_REALISM_ANCHORS_PATH", str(anchors_path))
    monkeypatch.setenv("EVAL_DEFAULT_USER_REALISM_SAMPLE_COUNT", "2")

    item = type("DatasetItem", (), {"metadata": {}})()
    item_input = {"persona": "Ops manager", "goal": "Evaluate fit", "constraint": "No call yet"}

    text = _extract_reference_examples_from_item(item, item_input)

    assert "Example 1:" in text
    assert "Before we schedule a demo, I need docs." in text


def test_extract_reference_examples_filters_low_quality_fallback_anchors(monkeypatch, tmp_path):
    anchors_path = tmp_path / "anchors.json"
    anchors_path.write_text(
        json.dumps(
            {
                "examples": [
                    "uhhh not sure",
                    "Can you walk me through implementation effort before we schedule a demo?",
                ]
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("EVAL_DEFAULT_USER_REALISM_ENABLED", "true")
    monkeypatch.setenv("EVAL_DEFAULT_USER_REALISM_ANCHORS_PATH", str(anchors_path))
    monkeypatch.setenv("EVAL_DEFAULT_USER_REALISM_SAMPLE_COUNT", "2")

    item = type("DatasetItem", (), {"metadata": {}})()
    item_input = {"persona": "Ops manager", "goal": "Evaluate fit", "constraint": "No call yet"}

    text = _extract_reference_examples_from_item(item, item_input)

    assert "walk me through implementation effort" in text.lower()
    assert "uhhh not sure" not in text.lower()


def test_normalize_tool_call_dict_rejects_unknown_tool():
    assert _normalize_tool_call_dict({"name": "unknown", "arguments": {}}) is None


def test_extract_tool_call_annotation_drops_invalid_tool_payload():
    remaining, tool_call = _extract_tool_call_annotation(
        '[TOOL_CALL] {"name":"unknown","arguments":{}}\nLet me explain that.'
    )
    assert tool_call is None
    assert remaining == "Let me explain that."


def test_extract_tool_call_annotation_handles_marker_mid_message():
    remaining, tool_call = _extract_tool_call_annotation(
        "Let me show you metrics.\n[TOOL_CALL] "
        '{"name":"fetch_video_segment","arguments":{"segment_ids":["a","b"]}}\n'
        "You are seeing the dashboard now."
    )

    assert tool_call == {
        "name": "fetch_video_segment",
        "arguments": {"segment_ids": ["a", "b"]},
    }
    assert "[TOOL_CALL]" not in remaining
    assert "Let me show you metrics." in remaining
    assert "You are seeing the dashboard now." in remaining


def test_format_transcript_as_text_omits_unknown_tool_calls_and_empty_agent_lines():
    transcript = [
        {"role": "agent", "content": "", "tool_call": {"name": "unknown", "arguments": {}}},
        {"role": "user", "content": "Can you show me pricing?"},
    ]

    rendered = format_transcript_as_text(transcript)

    assert "ToolCall: unknown {}" not in rendered
    assert "Agent:" not in rendered
    assert "User: Can you show me pricing?" in rendered


def test_format_transcript_as_text_adds_fallback_for_empty_agent_after_valid_tool_call():
    transcript = [
        {
            "role": "agent",
            "content": "",
            "tool_call": {"name": "fetch_video_segment", "arguments": {"segment_id": "abc"}},
        },
    ]

    rendered = format_transcript_as_text(transcript)

    assert "ToolCall: fetch_video_segment" in rendered
    assert "Agent: Let me pull up the most relevant demo segment for that." in rendered


def test_format_transcript_as_text_strips_inline_tool_call_markup_from_agent_content():
    transcript = [
        {
            "role": "agent",
            "content": (
                "I can show you that now.\n"
                '[TOOL_CALL] {"name":"fetch_video_segment","arguments":{"segment_id":"abc"}}\n'
                "You are now seeing the product overview."
            ),
            "tool_call": {"name": "fetch_video_segment", "arguments": {"segment_id": "abc"}},
        }
    ]

    rendered = format_transcript_as_text(transcript)

    assert rendered.count("ToolCall: fetch_video_segment") == 1
    assert "[TOOL_CALL]" not in rendered
    assert "I can show you that now." not in rendered
    assert "Agent: You are now seeing the product overview." in rendered


def test_format_transcript_as_text_strips_pre_tool_bridge_text_for_content_turns():
    transcript = [
        {
            "role": "agent",
            "content": (
                "That's a really common pain point. Let me show you how Hobbes handles that. "
                "Here's the platform - you're seeing the main dashboard and qualification metrics."
            ),
            "tool_call": {"name": "fetch_video_segment", "arguments": {"segment_ids": ["abc", "def"]}},
        }
    ]

    rendered = format_transcript_as_text(transcript)

    assert "Let me show you how Hobbes handles that" not in rendered
    assert "Agent: Here's the platform - you're seeing the main dashboard and qualification metrics." in rendered


def test_format_transcript_as_text_preserves_valid_visual_narration_opening():
    transcript = [
        {
            "role": "agent",
            "content": "What you're seeing here is the Background Knowledge section — this is where Hobbes learns your product.",
            "tool_call": {"name": "fetch_video_segment", "arguments": {"segment_id": "abc"}},
        }
    ]

    rendered = format_transcript_as_text(transcript)

    assert "Agent: What you're seeing here is the Background Knowledge section" in rendered


def test_format_transcript_as_text_keeps_schedule_turn_preamble():
    transcript = [
        {
            "role": "agent",
            "content": "Perfect - I've opened our calendar. Just pick a time that works.",
            "tool_call": {"name": "schedule_meeting", "arguments": {}},
        }
    ]

    rendered = format_transcript_as_text(transcript)

    assert "Agent: Perfect - I've opened our calendar. Just pick a time that works." in rendered


def test_parse_structured_transcript_text_handles_mixed_tool_call_formats():
    transcript_text = """
Agent: That's a fair challenge. I can show you how we track this.
[TOOL_CALL] {"name":"fetch_video_segment","arguments":{"segment_ids":["x1","x2","x3"]}}
You're now looking at the dashboard metrics.
User: How do you define qualification rate?
ToolCall: show_presentation_slide {"slide_number":2}
Agent:
"""

    parsed = _parse_structured_transcript_text(transcript_text)

    assert parsed[0]["role"] == "agent"
    assert parsed[0]["tool_call"] == {
        "name": "fetch_video_segment",
        "arguments": {"segment_ids": ["x1", "x2", "x3"]},
    }
    assert "[TOOL_CALL]" not in parsed[0]["content"]
    assert "You're now looking at the dashboard metrics." in parsed[0]["content"]
    assert parsed[1] == {"role": "user", "content": "How do you define qualification rate?"}
    assert parsed[2]["role"] == "agent"
    assert parsed[2]["tool_call"] == {
        "name": "show_presentation_slide",
        "arguments": {"slide_number": 2},
    }
    assert parsed[2]["content"] == "Let me bring up the slide that best answers that."


def test_generate_transcript_strips_pre_tool_bridge_text_from_content_turn(monkeypatch):
    responses = [
        "Hey there!",
        "Show me how qualification works.",
        (
            'ToolCall: fetch_video_segment {"segment_ids":["seg-1","seg-2"]}\n'
            "That's exactly what we solve. Let me show you how Hobbes handles that. "
            "Here's the platform - you're seeing the main dashboard and qualification metrics."
        ),
        "This is the next segment in the walkthrough.",
        "Thanks.",
        "Happy to help.",
    ]

    def _fake_generate_with_history(**kwargs):
        assert responses, f"Unexpected extra model call: {kwargs.get('user_message')}"
        return responses.pop(0)

    monkeypatch.setattr("evaluators.transcript_generator._get_openai_transcript_client", lambda: object())
    monkeypatch.setattr("evaluators.transcript_generator._get_langfuse_client", lambda: None)
    monkeypatch.setattr("evaluators.transcript_generator._generate_with_history_openai", _fake_generate_with_history)

    result = generate_transcript(
        persona="A sales leader evaluating qualification tooling.",
        goal="Understand how the product handles qualification.",
        constraint="Needs to move quickly.",
        sales_agent_prompt="You are a helpful sales agent.",
        config=TranscriptConfig(max_turns=2),
        agent_name="Hobbes",
        company_name="Demo",
    )

    transcript = result["transcript"]

    assert transcript[2]["tool_call"] == {
        "name": "fetch_video_segment",
        "arguments": {"segment_ids": ["seg-1", "seg-2"]},
    }
    assert transcript[2]["content"] == (
        "Here's the platform - you're seeing the main dashboard and qualification metrics."
    )


def test_parse_tool_call_line_rejects_malformed_json_payload():
    is_marker, parsed = _parse_tool_call_line(
        'ToolCall: fetch_video_segment {"segment_id":"abc"'
    )
    assert is_marker is True
    assert parsed is None


def test_has_malformed_tool_call_marker_detects_invalid_lines():
    assert _has_malformed_tool_call_marker(
        'ToolCall: fetch_video_segment {"segment_id":"abc"'
    )
    assert not _has_malformed_tool_call_marker(
        'ToolCall: fetch_video_segment {"segment_id":"abc"}'
    )


def test_incomplete_sentence_heuristics_detects_cutoff_agent_turns():
    assert _looks_like_incomplete_sentence("Hobbes uses what we call")
    assert not _looks_like_incomplete_sentence("Hobbes adapts in real time based on user intent.")



def test_generate_with_history_allows_unpunctuated_visitor_turns_when_relaxed():
    class _FakeClient:
        class messages:
            @staticmethod
            def create(**kwargs):
                return SimpleNamespace(content=[SimpleNamespace(type="text", text="Mostly inbound high-intent traffic")])

    history = []
    result = _generate_with_history(
        client=_FakeClient(),
        model="claude-sonnet-4-6",
        history=history,
        user_message="Respond naturally as the visitor.",
        temperature=0.7,
        max_output_tokens=200,
        system_instruction="visitor prompt",
        enforce_response_completeness=True,
        enforce_trailing_completeness=False,
    )

    assert result == "Mostly inbound high-intent traffic"
    assert history[-1]["content"] == "Mostly inbound high-intent traffic"


def test_tool_call_argument_validation_rejects_raw_wrappers():
    assert not _tool_call_arguments_look_valid(
        {
            "name": "fetch_video_segment",
            "arguments": {"raw": "segment_id='abc'"},
        }
    )
    assert _tool_call_arguments_look_valid(
        {
            "name": "fetch_video_segment",
            "arguments": {"segment_id": "abc"},
        }
    )
    assert _tool_call_arguments_look_valid(
        {
            "name": "show_presentation_slide",
            "arguments": {"slide_number": 2, "context": "showing speed to lead"},
        }
    )
    assert not _tool_call_arguments_look_valid(
        {
            "name": "show_presentation_slide",
            "arguments": {"context": "missing slide number"},
        }
    )


def test_enforce_user_turn_realism_trims_overlong_turns():
    raw = (
        "I understand your point and I want to double click. "
        "I also want to repeat the same concern with slightly different wording for emphasis. "
        "The issue is still that I need concrete proof before moving forward. "
        "Can you also explain it one more time in another way? "
        "Because I want to keep pressing the same question over and over again."
    )
    normalized = _enforce_user_turn_realism(raw, max_words=35, max_sentences=2)
    assert len(normalized.split()) <= 35
    # Ensure we keep only first 2 sentences worth of content.
    assert normalized.count(".") <= 2


def test_booking_intent_helpers_for_endgame_policy():
    assert _contains_booking_intent("Could you open the calendar for a meeting?")
    assert _goal_prefers_booking(
        goal="Evaluate fit and book a demo for implementation planning",
        constraint="Needs clear ROI details",
    )
    assert not _goal_prefers_booking(
        goal="Understand product briefly",
        constraint="No call for now, just browsing",
    )


def test_repetitive_user_turn_detection():
    prior_turns = [
        "How does this impact trust in the first interaction?",
        "How does this improve trust and rapport in first buyer interactions?",
    ]
    current = "How does this improve trust and rapport in that first interaction?"
    assert _is_repetitive_user_turn(current, prior_turns, threshold=0.45)


def test_tool_call_instrumentation_uses_toolcall_label():
    prompt = _with_eval_tool_call_instrumentation("Base prompt")

    assert "ToolCall: <tool_name> <json_arguments>" in prompt
    assert "[TOOL_CALL]" not in prompt
    assert "NEVER use argument wrappers" in prompt


def test_generate_transcript_expands_playlist_narration_turns(monkeypatch):
    responses = [
        "Hey there!",
        "Can you show me integrations?",
        (
            'ToolCall: fetch_video_segment {"segment_ids":["seg-1","seg-2","seg-3"]}\n'
            "Here is the first segment. Want to dig into integrations next?"
        ),
        "Here is the second segment in the flow. Want to see what those results look like?",
        "This is the final segment. Want to dive into integrations next?",
        "Yes, show me that.",
        "Great, let's continue.",
    ]

    def _fake_generate_with_history(**kwargs):
        assert responses, f"Unexpected extra model call: {kwargs.get('user_message')}"
        return responses.pop(0)

    monkeypatch.setattr("evaluators.transcript_generator._get_openai_transcript_client", lambda: object())
    monkeypatch.setattr("evaluators.transcript_generator._get_langfuse_client", lambda: None)
    monkeypatch.setattr("evaluators.transcript_generator._generate_with_history_openai", _fake_generate_with_history)

    result = generate_transcript(
        persona="A sales leader evaluating qualification tooling.",
        goal="Understand how the product handles qualification.",
        constraint="Needs to move quickly.",
        sales_agent_prompt="You are a helpful sales agent.",
        config=TranscriptConfig(max_turns=2),
        agent_name="Hobbes",
        company_name="Demo",
    )

    transcript = result["transcript"]
    roles = [msg["role"] for msg in transcript]
    assert roles == ["agent", "user", "agent", "agent", "agent", "user", "agent"]

    assert transcript[2]["tool_call"] == {
        "name": "fetch_video_segment",
        "arguments": {"segment_ids": ["seg-1", "seg-2", "seg-3"]},
    }
    assert transcript[2]["content"] == "Here is the first segment."
    assert "tool_call" not in transcript[3]
    assert "tool_call" not in transcript[4]
    assert transcript[3]["content"] == "Here is the second segment in the flow."
    assert transcript[4]["content"] == "This is the final segment. Want to dive into integrations next?"


def test_generate_transcript_adds_booking_marker_and_stops(monkeypatch):
    responses = [
        "Hey there!",
        "Yes, let's schedule time.",
        'ToolCall: schedule_meeting {}\nPerfect, opening the calendar now.',
    ]

    def _fake_generate_with_history(**kwargs):
        assert responses, f"Unexpected extra model call: {kwargs.get('user_message')}"
        return responses.pop(0)

    monkeypatch.setattr("evaluators.transcript_generator._get_openai_transcript_client", lambda: object())
    monkeypatch.setattr("evaluators.transcript_generator._get_langfuse_client", lambda: None)
    monkeypatch.setattr("evaluators.transcript_generator._generate_with_history_openai", _fake_generate_with_history)

    result = generate_transcript(
        persona="An ops manager.",
        goal="Book a follow-up meeting.",
        constraint="Wants quick next steps.",
        sales_agent_prompt="You are a helpful sales agent.",
        config=TranscriptConfig(max_turns=5),
        agent_name="Hobbes",
        company_name="Demo",
    )

    transcript = result["transcript"]
    assert [msg["role"] for msg in transcript] == ["agent", "user", "agent", "user"]
    assert transcript[2]["tool_call"] == {"name": "schedule_meeting", "arguments": {}}
    assert transcript[-1]["content"].startswith("User booked meeting:")


def test_generate_transcript_uses_fallback_when_visitor_turn_retries_exhaust(monkeypatch):
    def _fake_generate_with_history(**kwargs):
        prompt = kwargs.get("user_message", "")
        if prompt.startswith("A visitor has just connected"):
            return "Hey there! I'm Hobbes. What would you like to explore?"
        if "This is your first reply" in prompt:
            raise RuntimeError("Gemini response appears truncated or incomplete")
        return "Absolutely. I can show you how this works in practice."

    monkeypatch.setattr("evaluators.transcript_generator._get_openai_transcript_client", lambda: object())
    monkeypatch.setattr("evaluators.transcript_generator._get_langfuse_client", lambda: None)
    monkeypatch.setattr("evaluators.transcript_generator._generate_with_history_openai", _fake_generate_with_history)

    result = generate_transcript(
        persona="An operations leader.",
        goal="Evaluate fit and potentially book a demo.",
        constraint="Needs concise answers.",
        sales_agent_prompt="You are a helpful sales agent.",
        config=TranscriptConfig(max_turns=1),
        agent_name="Hobbes",
        company_name="Demo",
    )

    transcript = result["transcript"]
    assert "error" not in result
    assert [msg["role"] for msg in transcript] == ["agent", "user", "agent"]
    assert transcript[1]["content"].startswith(
        "This sounds promising. Could you open the calendar so I can discuss next steps with your team?"
    )
