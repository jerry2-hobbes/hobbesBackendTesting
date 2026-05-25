from __future__ import annotations

import pytest

from video_segmentation.services.gemini_segment_suggestion_service import (
    _apply_transcript_offset,
    _build_pass1_transcript_windows,
    _build_boundary_detection_prompt,
    _build_segment_labeling_prompt,
    _enforce_duration_constraints,
    _fallback_boundaries_without_transcript,
    _format_action_context_for_prompt,
    _merge_boundary_candidates,
    _summarize_boundary_evidence,
    _summarize_segment_actions,
)

pytestmark = pytest.mark.unit


def test_apply_transcript_offset_shifts_words_and_segments() -> None:
    words = [
        {"word": "hello", "start": 0.5, "end": 0.9},
        {"word": "world", "start": 1.0, "end": 1.4},
    ]
    transcript_segments = [
        {"start": 0.5, "end": 1.4, "text": "hello world"},
    ]

    _apply_transcript_offset(words, transcript_segments, 21.674)

    assert words[0]["word"] == "hello"
    assert words[0]["start"] == pytest.approx(22.174)
    assert words[0]["end"] == pytest.approx(22.574)
    assert words[1]["word"] == "world"
    assert words[1]["start"] == pytest.approx(22.674)
    assert words[1]["end"] == pytest.approx(23.074)
    assert transcript_segments[0]["text"] == "hello world"
    assert transcript_segments[0]["start"] == pytest.approx(22.174)
    assert transcript_segments[0]["end"] == pytest.approx(23.074)


def test_merge_boundary_candidates_prefers_hard_boundaries_and_filters_nearby_soft_ones() -> None:
    action_context = {
        "hard_boundaries": [
            {"time_seconds": 4.5, "reason": "navigation to dashboard"},
        ],
        "soft_boundaries": [
            {"time_seconds": 9.2, "reason": "large scroll jump (980px)"},
            {"time_seconds": 16.0, "reason": "new click interaction after dwell"},
        ],
    }

    merged = _merge_boundary_candidates(
        [9.0],
        action_context,
        video_duration=30.0,
        min_duration=6,
        target_duration=13,
    )

    assert 4.5 in merged
    assert 9.0 in merged
    assert 9.2 not in merged
    assert 16.0 in merged


def test_fallback_boundaries_without_transcript_prefers_action_context() -> None:
    boundaries = _fallback_boundaries_without_transcript(
        action_context={
            "hard_boundaries": [
                {"time_seconds": 12.0, "reason": "navigation to dashboard"},
                {"time_seconds": 28.0, "reason": "navigation to people"},
            ],
            "soft_boundaries": [
                {"time_seconds": 18.0, "reason": "large scroll jump (920px)"},
            ],
        },
        video_duration=40.0,
        min_duration=6,
        target_duration=13,
        max_duration=15,
    )

    assert boundaries == [12.0, 18.0, 28.0]


def test_fallback_boundaries_without_transcript_uses_time_slices_only_as_last_resort() -> None:
    boundaries = _fallback_boundaries_without_transcript(
        action_context=None,
        video_duration=40.0,
        min_duration=6,
        target_duration=13,
        max_duration=15,
    )

    assert boundaries == [15.0, 30.0]


def test_build_pass1_transcript_windows_splits_continuous_speech_with_action_boundaries() -> None:
    words = [
        {"word": f"w{i}", "start": float(i), "end": float(i) + 0.25}
        for i in range(18)
    ]

    windows = _build_pass1_transcript_windows(
        words,
        action_context={
            "hard_boundaries": [
                {"time_seconds": 6.4, "reason": "navigation to dashboard"},
                {"time_seconds": 12.4, "reason": "navigation to settings"},
            ]
        },
        target_duration=13,
    )

    assert len(windows) == 3
    assert windows[0]["start"] == 0.0
    assert windows[0]["end"] == 6.25
    assert windows[1]["start"] == 7.0
    assert windows[1]["end"] == 12.25
    assert windows[2]["start"] == 13.0


def test_build_pass1_transcript_windows_caps_long_continuous_narration_without_pauses() -> None:
    words = [
        {"word": f"w{i}", "start": i * 0.32, "end": i * 0.32 + 0.2}
        for i in range(70)
    ]

    windows = _build_pass1_transcript_windows(
        words,
        action_context=None,
        target_duration=13,
    )

    assert len(windows) >= 2
    assert all(window["text"] for window in windows)
    assert max(window["end"] - window["start"] for window in windows) <= 12.5


def test_enforce_duration_constraints_keeps_short_segment_when_both_edges_are_hard_boundaries() -> None:
    segments = [
        {"start": 0.0, "end": 8.0},
        {"start": 8.0, "end": 10.0},
        {"start": 10.0, "end": 16.0},
    ]
    action_context = {
        "hard_boundaries": [
            {"time_seconds": 8.0, "reason": "navigation to dashboard"},
            {"time_seconds": 10.0, "reason": "navigation to settings"},
        ]
    }

    enforced = _enforce_duration_constraints(
        segments,
        words=[],
        min_dur=6,
        max_dur=15,
        target_dur=13,
        action_context=action_context,
    )

    assert enforced == segments


def test_enforce_duration_constraints_merges_toward_target_when_boundary_allows() -> None:
    segments = [
        {"start": 0.0, "end": 5.0},
        {"start": 5.0, "end": 8.0},
        {"start": 8.0, "end": 14.0},
    ]
    action_context = {
        "hard_boundaries": [
            {"time_seconds": 8.0, "reason": "navigation to settings"},
        ]
    }

    enforced = _enforce_duration_constraints(
        segments,
        words=[],
        min_dur=6,
        max_dur=15,
        target_dur=13,
        action_context=action_context,
    )

    assert enforced == [
        {"start": 0.0, "end": 8.0},
        {"start": 8.0, "end": 14.0},
    ]


def test_enforce_duration_constraints_splits_leading_silence_before_narration() -> None:
    segments = [
        {"start": 16.9, "end": 29.9},
    ]
    words = [
        {"word": "This", "start": 22.563, "end": 22.8},
        {"word": "dashboard", "start": 22.9, "end": 23.3},
    ]

    enforced = _enforce_duration_constraints(
        segments,
        words=words,
        min_dur=6,
        max_dur=15,
        target_dur=13,
        action_context=None,
    )

    assert len(enforced) == 2
    assert enforced[0]["start"] == pytest.approx(16.9)
    assert enforced[0]["end"] == pytest.approx(22.563)
    assert enforced[1]["start"] == pytest.approx(22.563)
    assert enforced[1]["end"] == pytest.approx(29.9)


def test_format_action_context_for_prompt_includes_timeline_hints() -> None:
    prompt_section = _format_action_context_for_prompt(
        {
            "timeline_summary": "1 hard boundary, 2 interaction episodes",
            "hard_boundaries": [
                {"time_seconds": 12.0, "reason": "navigation to reports"},
            ],
            "soft_boundaries": [
                {"time_seconds": 16.0, "reason": "large scroll jump (900px)"},
            ],
            "episodes": [
                {
                    "start_time": 12.0,
                    "end_time": 18.0,
                    "summary": "click around reports on https://app.example.com/reports",
                }
            ],
        }
    )

    assert "INTERACTION TIMELINE HINTS" in prompt_section
    assert "Timeline summary" in prompt_section
    assert "0:12" in prompt_section
    assert "navigation to reports" in prompt_section
    assert "Soft boundaries" in prompt_section
    assert "large scroll jump (900px)" in prompt_section


def test_build_boundary_detection_prompt_spells_out_evidence_priority_and_conflict_rules() -> None:
    prompt = _build_boundary_detection_prompt(
        transcript_text="[1] First chunk\n[2] Second chunk",
        transcript_chunk_count=2,
        min_duration=6,
        target_duration=13,
        max_duration=15,
        custom_instructions="Favor clean feature transitions.",
        action_context={
            "timeline_summary": "1 hard boundary, 1 interaction episode",
            "hard_boundaries": [
                {"time_seconds": 8.0, "reason": "navigation to settings"},
            ],
            "soft_boundaries": [],
            "episodes": [
                {
                    "start_time": 8.0,
                    "end_time": 10.0,
                    "summary": "click around settings on https://app.example.com/settings",
                }
            ],
        },
    )

    assert "SEGMENT DEFINITION" in prompt
    assert "one reusable product moment" in prompt
    assert "EVIDENCE PRIORITY" in prompt
    assert "Interaction events identify where user intent" in prompt
    assert "CONFLICT RESOLUTION" in prompt
    assert "Prefer fewer, cleaner boundaries" in prompt
    assert "navigation to settings" in prompt


def test_build_segment_labeling_prompt_requires_boundary_quality_output() -> None:
    prompt = _build_segment_labeling_prompt(
        video_duration=31.0,
        segment_count=2,
        segments_block=(
            "Segment 1 (0.0s - 13.0s (0:00 - 0:13)):\n"
            "Narration: (no speech in this segment)\n"
            "Phase: pre-narration setup. This segment occurs before any narration begins. "
            "Do not use later narration to label it."
        ),
        min_duration=6,
        target_duration=13,
        max_duration=15,
        custom_instructions=None,
    )

    assert "boundary_quality" in prompt
    assert "boundary_notes" in prompt
    assert "Use narration to name the user intent" in prompt
    assert "video to verify what is actually on screen" in prompt
    assert "Do not project narration from a later segment backward" in prompt
    assert "startup, login, and loading segments should stay startup, login, or loading" in prompt


def test_summarize_boundary_evidence_includes_hard_and_soft_boundaries() -> None:
    evidence = _summarize_boundary_evidence(
        {"start": 12.0, "end": 18.0},
        {
            "hard_boundaries": [
                {"time_seconds": 12.3, "reason": "navigation to reports"},
            ],
            "soft_boundaries": [
                {"time_seconds": 17.5, "reason": "large scroll jump (1200px)"},
            ],
        },
    )

    assert evidence == [
        {
            "time_seconds": 12.3,
            "type": "hard_boundary",
            "reason": "navigation to reports",
        },
        {
            "time_seconds": 17.5,
            "type": "soft_boundary",
            "reason": "large scroll jump (1200px)",
        },
    ]


def test_summarize_segment_actions_prefers_meaningful_action_over_mousemove() -> None:
    summary = _summarize_segment_actions(
        {"start": 0.0, "end": 5.0},
        {
            "episodes": [
                {
                    "start_time": 0.0,
                    "end_time": 5.0,
                    "primary_action": "click",
                    "actions": ["mousemove", "mousemove", "click"],
                    "page_url": "https://app.example.com/dashboard",
                    "summary": "click around dashboard on https://app.example.com/dashboard",
                }
            ]
        },
    )

    assert summary == {
        "primary_action": "click",
        "page_url": "https://app.example.com/dashboard",
        "action_count": 3,
        "episodes": [
            {
                "start_time": 0.0,
                "end_time": 5.0,
                "summary": "click around dashboard on https://app.example.com/dashboard",
            }
        ],
    }
