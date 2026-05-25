from __future__ import annotations

import pytest

import daytona_demo.model_planner as model_planner
from daytona_demo.agentic_demo_runner import AgenticToolCall, decision_from_agentic_tool_call
from daytona_demo.agent import plan_agent_step, resolve_user_target
from daytona_demo.model_planner import (
    ModelPlannerStep,
    build_model_input,
    build_page_model,
    decision_from_model_step,
    screenshot_data_url,
)
from daytona_demo.visual_demo_runner import VisualToolCall, decision_from_visual_tool_call


def _session_element(index: int, y: int) -> dict:
    return {
        "element_id": f"el_{20 + index}",
        "role": "button",
        "text": f"person{index}@example.com Apr {index}, 07:5{index} PM · {index}m {index}s",
        "type": "button",
        "bounds": {"x": 300, "y": y, "width": 349, "height": 57},
        "visible": True,
    }


def _person_element(index: int, y: int) -> dict:
    return {
        "element_id": f"person_{index}",
        "role": "row",
        "tag": "tr",
        "text": f"Person {index} person{index}@example.com",
        "href": f"https://preview.example.com/people/person{index}%40example.com",
        "bounds": {"x": 300, "y": y, "width": 420, "height": 57},
        "visible": True,
    }


def test_resolve_user_target_selects_nth_visible_candidate() -> None:
    latest_event = {
        "interactive_elements": [
            *[_session_element(index, 200 + index * 57) for index in range(1, 6)],
        ]
    }

    resolution = resolve_user_target(
        latest_event=latest_event,
        user_request="click the 4th item",
    )

    assert resolution
    assert resolution["intent"] == "target_ordinal_item"
    assert resolution["ordinal"]["ordinal"] == 4
    assert resolution["resolved_target_id"] == "el_24"
    assert resolution["candidate_count"] == 5


def test_resolve_user_target_supports_last_and_newest() -> None:
    latest_event = {
        "interactive_elements": [
            *[_session_element(index, 200 + index * 57) for index in range(1, 4)],
        ]
    }

    last = resolve_user_target(
        latest_event=latest_event,
        user_request="open the last one",
    )
    newest = resolve_user_target(
        latest_event=latest_event,
        user_request="open the newest one",
    )

    assert last and last["ordinal"]["kind"] == "last"
    assert last["resolved_target_id"] == "el_23"
    assert newest and newest["ordinal"]["source"] == "newest"
    assert newest["resolved_target_id"] == "el_21"


def test_resolve_user_target_returns_none_without_ordinal_in_request() -> None:
    latest_event = {
        "interactive_elements": [_person_element(1, 317)],
    }

    assert (
        resolve_user_target(
            latest_event=latest_event,
            user_request="click into the person",
        )
        is None
    )


def test_resolve_user_target_reports_no_candidates_when_none_visible() -> None:
    resolution = resolve_user_target(
        latest_event={"interactive_elements": []},
        user_request="click the first one",
    )

    assert resolution
    assert resolution["resolved_target_id"] is None
    assert resolution["candidate_count"] == 0


def test_build_page_model_includes_generic_rows_without_app_specific_labels() -> None:
    page_model = build_page_model(
        {
            "url": "https://preview.example.com/people",
            "path": "/people",
            "title": "People",
            "visible_text": "List of people arjun@salesforce.com 415-555-1212",
            "interactive_elements": [
                {
                    "element_id": "row_1",
                    "role": "row",
                    "tag": "tr",
                    "text": "1 arjun@salesforce.com Company Salesforce",
                    "href": "https://preview.example.com/people/arjun%40salesforce.com",
                    "nearby_text": "People table",
                    "bounds": {"x": 301, "y": 317, "width": 2102, "height": 63},
                    "visible": True,
                }
            ],
        }
    )

    assert page_model["path"] == "/people"
    assert page_model["candidates"][0]["id"] == "row_1"
    assert page_model["candidates"][0]["role"] == "row"
    assert "arjun@salesforce.com" not in page_model["visible_text"]
    assert "415-555-1212" not in page_model["visible_text"]
    assert page_model["candidates"][0]["text"] == "1 [email] Company Salesforce"
    assert page_model["candidates"][0]["href"] == "https://preview.example.com/people/[email]"


def test_build_page_model_includes_screenshot_metadata_without_raw_image() -> None:
    data_url = "data:image/png;base64," + ("a" * 16)
    event = {
        "title": "People",
        "path": "/people",
        "screenshot": {
            "data_url": data_url,
            "mime_type": "image/png",
            "width": 1280,
            "height": 720,
            "captured_at": "2026-04-25T02:00:00Z",
        },
    }

    page_model = build_page_model(event)

    assert page_model["screenshot"] == {
        "available": True,
        "mime_type": "image/png",
        "width": 1280,
        "height": 720,
        "capture_mode": None,
        "coordinate_space": None,
        "captured_at": "2026-04-25T02:00:00Z",
    }
    assert screenshot_data_url(event) == data_url
    assert data_url not in str(page_model)


def test_build_model_input_attaches_screenshot_when_available() -> None:
    data_url = "data:image/png;base64," + ("a" * 16)

    model_input = build_model_input(
        "Observe this page.",
        latest_event={"screenshot": {"data_url": data_url}},
    )

    assert isinstance(model_input, list)
    content = model_input[0]["content"]
    assert content[0] == {"type": "input_text", "text": "Observe this page."}
    assert content[1] == {"type": "input_image", "image_url": data_url}


def test_model_decision_clicks_visible_target_through_safety_wrapper() -> None:
    decision = decision_from_model_step(
        latest_event={
            "title": "People",
            "path": "/people",
            "interactive_elements": [
                {
                    "element_id": "row_1",
                    "role": "row",
                    "tag": "tr",
                    "text": "1 arjun@salesforce.com Company Salesforce",
                    "bounds": {"x": 301, "y": 317, "width": 2102, "height": 63},
                    "visible": True,
                }
            ],
        },
        step=ModelPlannerStep(
            action="click",
            target_id="row_1",
            rationale="This is the first visible person row.",
            narration="I am opening the first person.",
            confidence=0.88,
            wait_for="person profile page",
        ),
        mode="act",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["highlight", "scroll", "click"]},
        max_candidates=5,
    )

    assert decision.selected_command == {"type": "click", "target_id": "row_1"}
    assert decision.safety["blocked"] is False
    assert decision.target_resolution
    assert decision.target_resolution["planner"] == "model"


def test_model_decision_blocks_missing_target() -> None:
    decision = decision_from_model_step(
        latest_event={"title": "People", "path": "/people", "interactive_elements": []},
        step=ModelPlannerStep(
            action="click",
            target_id="missing",
            rationale="Click a missing row.",
            narration="I am opening it.",
            confidence=0.5,
        ),
        mode="act",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["highlight", "scroll", "click"]},
        max_candidates=5,
    )

    assert decision.selected_command is None
    assert decision.safety["blocked"] is True
    assert decision.safety["reason"] == "model_target_not_visible"


def test_model_decision_blocks_disallowed_action() -> None:
    decision = decision_from_model_step(
        latest_event={
            "title": "People",
            "path": "/people",
            "interactive_elements": [
                {
                    "element_id": "row_1",
                    "role": "row",
                    "tag": "tr",
                    "text": "1 arjun@salesforce.com Company Salesforce",
                    "bounds": {"x": 301, "y": 317, "width": 2102, "height": 63},
                    "visible": True,
                }
            ],
        },
        step=ModelPlannerStep(
            action="click",
            target_id="row_1",
            rationale="This is the first visible person row.",
            narration="I am opening the first person.",
            confidence=0.88,
        ),
        mode="act",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["highlight"]},
        max_candidates=5,
    )

    assert decision.selected_command is None
    assert decision.safety["blocked"] is True
    assert decision.safety["reason"] == "model_action_not_allowed"


def test_agentic_tool_call_allows_model_owned_navigation_before_target_exists() -> None:
    decision = decision_from_agentic_tool_call(
        latest_event={
            "title": "Home",
            "path": "/",
            "interactive_elements": [
                {
                    "element_id": "nav_people",
                    "role": "link",
                    "tag": "a",
                    "text": "People",
                    "href": "https://preview.example.com/people",
                    "bounds": {"x": 12, "y": 229, "width": 232, "height": 32},
                    "visible": True,
                }
            ],
        },
        user_request="go to the people view, click into the first person, and then the third session",
        tool_call=AgenticToolCall(
            tool="click_candidate",
            target_id="nav_people",
            rationale="The user wants the People view first, and the People navigation link is visible.",
            narration="I am opening People first.",
            expected_outcome="People table becomes visible",
        ),
        mode="act",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["highlight", "scroll", "click"]},
        max_candidates=5,
    )

    assert decision.selected_command == {"type": "click", "target_id": "nav_people"}
    assert decision.safety["blocked"] is False
    assert decision.target_resolution
    assert decision.target_resolution["planner"] == "agentic"


def test_agentic_tool_call_rejects_wrong_target_for_explicit_ordinal() -> None:
    decision = decision_from_agentic_tool_call(
        latest_event={
            "title": "People",
            "path": "/people",
            "interactive_elements": [
                _person_element(1, 317),
                _person_element(2, 380),
            ],
        },
        user_request="click into the first person",
        tool_call=AgenticToolCall(
            tool="click_candidate",
            target_id="person_2",
            rationale="Open a person row.",
            narration="Opening this person.",
        ),
        mode="act",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["highlight", "scroll", "click"]},
        max_candidates=5,
    )

    assert decision.selected_command is None
    assert decision.safety["blocked"] is True
    assert decision.safety["reason"] == "tool_target_mismatches_explicit_request"


def test_agentic_tool_call_accepts_correct_target_for_explicit_ordinal() -> None:
    decision = decision_from_agentic_tool_call(
        latest_event={
            "title": "People",
            "path": "/people",
            "interactive_elements": [
                _person_element(1, 317),
                _person_element(2, 380),
            ],
        },
        user_request="click into the first person",
        tool_call=AgenticToolCall(
            tool="click_candidate",
            target_id="person_1",
            rationale="Open the first visible person row.",
            narration="Opening the first person.",
        ),
        mode="act",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["highlight", "scroll", "click"]},
        max_candidates=5,
    )

    assert decision.selected_command == {"type": "click", "target_id": "person_1"}
    assert decision.safety["blocked"] is False


def test_visual_tool_call_clicks_grounded_coordinate() -> None:
    decision = decision_from_visual_tool_call(
        latest_event={
            "title": "People",
            "path": "/people",
            "viewport": {"width": 1200, "height": 800},
            "interactive_elements": [_person_element(1, 317)],
        },
        tool_call=VisualToolCall(
            tool="click_at",
            x=360,
            y=340,
            rationale="The screenshot shows the first person row at this point.",
            narration="Opening the first person.",
            confidence=0.88,
        ),
        mode="act",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["point", "scroll", "click"]},
        max_candidates=5,
    )

    assert decision.selected_command == {"type": "click_at", "x": 360, "y": 340}
    assert decision.safety["blocked"] is False
    assert decision.target_resolution
    assert decision.target_resolution["planner"] == "visual"
    assert decision.target_resolution["grounded_element_id"] == "person_1"
    assert decision.target_resolution["point"] == {"x": 360, "y": 340}
    assert decision.target_resolution["execution_point"] == {"x": 360, "y": 340}


def test_visual_tool_call_insets_edge_clicks_inside_grounded_element() -> None:
    decision = decision_from_visual_tool_call(
        latest_event={
            "title": "Home",
            "path": "/",
            "viewport": {"width": 1920, "height": 1080},
            "interactive_elements": [
                {
                    "element_id": "people_nav",
                    "role": "link",
                    "tag": "a",
                    "text": "People",
                    "bounds": {"x": 12, "y": 229, "width": 232, "height": 32},
                    "visible": True,
                }
            ],
        },
        tool_call=VisualToolCall(
            tool="click_at",
            x=12,
            y=229,
            rationale="The People nav item is visible here.",
            narration="Opening People.",
            confidence=0.8,
        ),
        mode="act",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["point", "scroll", "click"]},
        max_candidates=5,
    )

    assert decision.selected_command == {"type": "click_at", "x": 24, "y": 237}
    assert decision.safety["blocked"] is False
    assert decision.target_resolution["grounded_element_id"] == "people_nav"
    assert decision.target_resolution["execution_point"] == {"x": 24, "y": 237}


def test_visual_tool_call_accepts_common_model_tool_aliases() -> None:
    click_call = VisualToolCall.model_validate(
        {
            "tool": "click",
            "x": 360,
            "y": 340,
            "amount": 0,
            "rationale": "Open the visible row.",
            "narration": "Opening it.",
        }
    )
    highlight_call = VisualToolCall.model_validate(
        {
            "tool": "highlight",
            "x": 360,
            "y": 340,
            "rationale": "Point at the visible row.",
            "narration": "Pointing it out.",
        }
    )

    assert click_call.tool == "click_at"
    assert click_call.amount == 600
    assert highlight_call.tool == "point"


def test_visual_tool_call_blocks_ungrounded_click() -> None:
    decision = decision_from_visual_tool_call(
        latest_event={
            "title": "People",
            "path": "/people",
            "viewport": {"width": 1200, "height": 800},
            "interactive_elements": [_person_element(1, 317)],
        },
        tool_call=VisualToolCall(
            tool="click_at",
            x=20,
            y=20,
            rationale="Click the top-left corner.",
            narration="Clicking there.",
        ),
        mode="act",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["point", "scroll", "click"]},
        max_candidates=5,
    )

    assert decision.selected_command is None
    assert decision.safety["blocked"] is True
    assert decision.safety["reason"] == "coordinate_not_grounded"


def test_visual_tool_call_blocks_non_viewport_coordinate_space() -> None:
    decision = decision_from_visual_tool_call(
        latest_event={
            "title": "People",
            "path": "/people",
            "viewport": {"width": 1200, "height": 800},
            "screenshot": {
                "width": 1600,
                "height": 1000,
                "coordinate_space": "display-media",
            },
            "interactive_elements": [_person_element(1, 317)],
        },
        tool_call=VisualToolCall(
            tool="click_at",
            x=360,
            y=340,
            rationale="The screenshot shows the first person row at this point.",
            narration="Opening the first person.",
            confidence=0.88,
        ),
        mode="act",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["point", "scroll", "click"]},
        max_candidates=5,
    )

    assert decision.selected_command is None
    assert decision.safety["blocked"] is True
    assert decision.safety["reason"] == "screenshot_coordinate_space_mismatch"


def test_visual_tool_call_scales_browser_viewport_coordinate() -> None:
    decision = decision_from_visual_tool_call(
        latest_event={
            "title": "People",
            "path": "/people",
            "viewport": {"width": 1200, "height": 800},
            "screenshot": {
                "width": 2400,
                "height": 1600,
                "coordinate_space": "browser-viewport",
            },
            "interactive_elements": [_person_element(1, 317)],
        },
        tool_call=VisualToolCall(
            tool="click_at",
            x=720,
            y=680,
            rationale="The screenshot shows the first person row at this point.",
            narration="Opening the first person.",
            confidence=0.88,
        ),
        mode="act",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["point", "scroll", "click"]},
        max_candidates=5,
    )

    assert decision.selected_command == {"type": "click_at", "x": 360, "y": 340}
    assert decision.safety["blocked"] is False
    assert decision.target_resolution
    assert decision.target_resolution["coordinate_metadata"]["normalized_point"] == {"x": 360, "y": 340}


def test_visual_tool_call_points_without_dom_target() -> None:
    decision = decision_from_visual_tool_call(
        latest_event={
            "title": "People",
            "path": "/people",
            "viewport": {"width": 1200, "height": 800},
            "interactive_elements": [],
        },
        tool_call=VisualToolCall(
            tool="point",
            x=500,
            y=220,
            rationale="The screenshot shows the relevant section here.",
            narration="Pointing this out.",
        ),
        mode="guide",
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["point", "scroll", "click"]},
        max_candidates=5,
    )

    assert decision.selected_command == {"type": "point", "x": 500, "y": 220}
    assert decision.safety["blocked"] is False


@pytest.mark.asyncio
async def test_call_model_planner_returns_none_when_provider_fails(monkeypatch) -> None:
    class FakeResponses:
        async def create(self, **kwargs):
            raise RuntimeError("provider unavailable")

    class FakeClient:
        responses = FakeResponses()

    monkeypatch.setattr(model_planner, "_get_openai_client", lambda: FakeClient())

    step = await model_planner.call_model_planner(
        latest_event={"title": "People", "path": "/people", "interactive_elements": []},
        user_request="open people",
        mode="act",
        policy={"allowed_actions": ["highlight", "scroll", "click"]},
        max_candidates=5,
    )

    assert step is None


def test_plan_agent_step_uses_ordinal_resolution_for_click() -> None:
    latest_event = {
        "title": "Sessions | Hobbes",
        "path": "/analytics/sessions",
        "visible_text": "Sessions list",
        "interactive_elements": [
            *[_session_element(index, 200 + index * 57) for index in range(1, 6)],
        ],
    }

    decision = plan_agent_step(
        latest_event=latest_event,
        objective="session",
        user_request="click the fourth session",
        mode="act",
        max_candidates=3,
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["highlight", "scroll", "click"]},
    )

    assert decision.selected_command == {"type": "click", "target_id": "el_24"}
    assert decision.target_resolution
    assert decision.target_resolution["resolved_target_id"] == "el_24"
    assert decision.candidates[0]["element_id"] == "el_24"
    assert "resolved target" in decision.rationale


def test_plan_agent_step_blocks_when_explicit_session_target_is_missing() -> None:
    latest_event = {
        "title": "Sessions | Hobbes",
        "path": "/analytics/sessions",
        "visible_text": "Sessions 0 No sessions yet",
        "interactive_elements": [
            {"element_id": "el_filter", "role": "button", "text": "All Sessions", "visible": True},
            {"element_id": "el_search", "role": "button", "text": "Search", "visible": True},
        ],
    }

    decision = plan_agent_step(
        latest_event=latest_event,
        objective="session",
        user_request="click the fourth session",
        mode="act",
        max_candidates=3,
        allow_submit=False,
        allow_sensitive=False,
        policy={"allowed_actions": ["highlight", "scroll", "click"]},
    )

    assert decision.selected_command is None
    assert decision.safety["blocked"] is True
    assert decision.safety["reason"] == "explicit_target_not_found"
    assert decision.target_resolution
    assert decision.target_resolution["resolved_target_id"] is None



