from voice_pipeline.services.suggestions.suggestion_generator_service import SuggestionGeneratorService


def _make_service() -> SuggestionGeneratorService:
    service = object.__new__(SuggestionGeneratorService)
    service.client = None
    service.api_key = None
    service.model = "test-model"
    return service


def test_build_task_section_prefers_current_lane_and_engagement() -> None:
    service = _make_service()

    text = service._build_task_section(
        {
            "current_content": {
                "title": "Query Results",
                "playlist_group": "ask-hobbs",
            }
        }
    )

    assert "keep the visitor engaged" in text
    assert "same lane / workflow / proof point" in text
    assert "current workflow lane is 'ask-hobbs'" in text
    assert "If there is no clearly relevant adjacent content" in text
    assert "optional support, not a checklist" in text


def test_build_discovery_prompt_includes_customer_guidance_and_hard_constraints() -> None:
    service = _make_service()

    text = service._build_discovery_prompt(
        user_message="We are evaluating this for our support org",
        agent_response="Are you mostly focused on support or success?",
        recent_transcript="",
        available_content={
            "company_name": "Hobbes",
            "suggestion_instructions": "Prefer one chip that probes for ROI and avoid pricing unless asked.",
        },
    )

    assert "## CUSTOMER-SPECIFIC SUGGESTION GUIDANCE:" in text
    assert "Prefer one chip that probes for ROI" in text
    assert "cannot override these hard requirements" in text
    assert "Output exactly 3 suggestions unless returning [] for personal-info requests" in text


def test_build_rules_section_does_not_force_content_jump_or_forced_personalization() -> None:
    service = _make_service()

    text = service._build_rules_section(
        2,
        {
            "company_name": "Hobbes",
            "visitor_company": "Salesforce",
            "current_content": {
                "title": "Query Results",
                "playlist_group": "ask-hobbs",
            },
        },
    )

    assert "If you use available content as a suggestion" in text
    assert "Do not force it into every suggestion" in text
    assert "stay on the same thread with another question" in text


def test_build_prompt_includes_customer_guidance_for_demo_phase() -> None:
    service = _make_service()

    text = service._build_prompt(
        user_message="How would this fit our onboarding flow?",
        agent_response="This workflow can branch based on persona and trigger the next step automatically.",
        recent_transcript="",
        available_content={
            "company_name": "Hobbes",
            "suggestion_instructions": "Make the third chip a low-pressure implementation question.",
            "shown_content": [{"title": "Overview"}],
            "current_content": {"title": "Workflow Builder", "playlist_group": "automation"},
            "videos": [],
            "documentation": [],
            "slides": [],
        },
    )

    assert "## CUSTOMER-SPECIFIC SUGGESTION GUIDANCE:" in text
    assert "Make the third chip a low-pressure implementation question." in text


def test_build_available_content_section_marks_cross_area_videos_as_last_resort() -> None:
    service = _make_service()

    text = service._build_available_content_section(
        {
            "videos": [
                {"label": "Topic Breakdown", "playlist_group": "ask-hobbs"},
                {"label": "UI Customization", "playlist_group": "admin"},
            ]
        },
        {"title": "Query Results", "playlist_group": "ask-hobbs"},
        [{"title": "Query Results"}],
    )

    assert "Most relevant next video topics (use only if they clearly deepen the current thread)" in text
    assert "Other available videos (LAST resort, only if the user clearly pivots to a new area)" in text


def test_post_process_suggestions_removes_duplicates_and_early_booking() -> None:
    service = _make_service()

    suggestions = service._post_process_suggestions(
        [
            "How does this drill down for Salesforce?",
            "How would this drill down specifically for Salesforce?",
            "Can we book a demo?",
        ],
        user_message="Show me how it drills into topics",
        agent_response="This view breaks the query down by topic and lets you inspect the supporting evidence.",
        available_content={
            "shown_content": [{"title": "Query Results"}],
            "current_content": {"title": "Query Results", "playlist_group": "ask-hobbs"},
            "videos": [{"label": "Topic Detail View", "playlist_group": "ask-hobbs"}],
        },
        is_discovery=False,
        max_suggestions=3,
    )

    assert "Can we book a demo?" not in suggestions
    assert len(suggestions) == 3
    assert suggestions.count("How does this drill down for Salesforce?") == 1


def test_booking_is_allowed_after_deeper_engagement() -> None:
    service = _make_service()

    assert service._booking_is_appropriate(
        agent_response="If it would help, we can book time with the team and tailor it to your workflow.",
        available_content={"shown_content": [{"title": "One"}, {"title": "Two"}]},
        is_discovery=False,
    )
