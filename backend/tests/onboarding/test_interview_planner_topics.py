import pytest

from onboarding.services.interview_planner_service import InterviewPlannerService


pytestmark = pytest.mark.unit


def _service() -> InterviewPlannerService:
    return InterviewPlannerService.__new__(InterviewPlannerService)


def test_product_demos_topic_is_available() -> None:
    service = _service()

    topic = service.get_topic_by_id("product_demos")

    assert topic is not None
    assert topic["name"] == "Product Demos"
    assert topic["target_fields"] == ["company_prompt_body", "tools_policy_prompt"]


def test_product_demos_topic_appears_after_sales_process() -> None:
    service = _service()

    topic_ids = [topic["id"] for topic in service.get_all_topics()]

    assert topic_ids.index("sales_process") < topic_ids.index("product_demos")
    assert topic_ids.index("product_demos") < topic_ids.index("ideal_customer")


def test_build_topic_list_skips_product_demos_without_video_context() -> None:
    service = _service()

    topics = service._build_topic_list(
        confidence={"company_prompt_body": 0.2, "tools_policy_prompt": 0.2},
        gaps=[],
        facets={},
        demo_video_facets={},
    )

    topic_ids = [topic["id"] for topic in topics]
    assert "product_demos" not in topic_ids


def test_build_topic_list_does_not_use_generic_knowledge_asset_video_context_for_product_demos() -> None:
    service = _service()

    topics = service._build_topic_list(
        confidence={"company_prompt_body": 0.2, "tools_policy_prompt": 0.2},
        gaps=[],
        facets={
            "video_content": {
                "product_capabilities": ["dashboard setup", "permissions management"],
                "key_topics": ["admin workflows", "team onboarding"],
                "demo_flow_summary": "starting in setup, then moving into permissions",
            }
        },
        demo_video_facets={},
    )

    topic_ids = [topic["id"] for topic in topics]

    assert "product_demos" not in topic_ids


def test_build_topic_list_grounds_product_demo_question_in_demo_video_understanding() -> None:
    service = _service()

    topics = service._build_topic_list(
        confidence={"company_prompt_body": 0.2, "tools_policy_prompt": 0.2},
        gaps=[],
        facets={},
        demo_video_facets={
            "video_content": {
                "product_capabilities": ["dashboard setup", "permissions management"],
                "key_topics": ["admin workflows", "team onboarding"],
                "demo_flow_summary": "starting in setup, then moving into permissions",
            }
        },
    )

    product_demos = next(topic for topic in topics if topic["id"] == "product_demos")
    question = product_demos["questions"][0]["question"]

    assert "uploaded product demos" in question
    assert "dashboard setup" in question
    assert "permissions management" in question
    assert "clarify, correct, or reframe" in question


def test_generate_rubric_from_facets_respects_existing_confidence() -> None:
    service = _service()

    rubric = service.generate_rubric_from_facets(
        facets={
            "product": {"name": "Acme", "description": "Product description"},
            "features": [{"name": "Feature A"}, {"name": "Feature B"}],
        },
        existing_confidence={
            "company_prompt_body": 0.9,
            "company_name": 0.9,
            "agent_name": 0.9,
        },
    )

    topic_ids = [topic["id"] for topic in rubric["topics"]]

    assert "product_overview" not in topic_ids
    assert rubric["initial_confidence"]["company_prompt_body"] >= 0.9


def test_generate_rubric_from_facets_keeps_topic_when_open_question_exists() -> None:
    service = _service()

    rubric = service.generate_rubric_from_facets(
        facets={
            "product": {"name": "Acme", "description": "Product description", "primary_function": "Automation"},
            "features": [{"name": "Feature A"}, {"name": "Feature B"}],
        },
        existing_confidence={
            "company_prompt_body": 0.95,
            "calendar_link": 0.95,
        },
        existing_open_questions=[
            {
                "question": "What discovery questions should the agent ask before booking?",
                "topic_id": "sales_process",
                "source": "synthesis_unknown",
            }
        ],
    )

    sales_process = next(topic for topic in rubric["topics"] if topic["id"] == "sales_process")

    assert sales_process["forced_by_open_questions"] is True
    assert sales_process["questions"][0]["question"] == "What discovery questions should the agent ask before booking?"


def test_generate_rubric_from_facets_keeps_topic_when_synthesis_unknown_exists() -> None:
    service = _service()

    rubric = service.generate_rubric_from_facets(
        facets={
            "pricing": {"model": "usage-based"},
        },
        existing_confidence={
            "company_prompt_body": 0.95,
        },
        synthesis={
            "confidence_assessment": {
                "unknown": [
                    {
                        "topic_id": "customer_questions",
                        "question": "What are your pricing tiers and when should the agent disclose them?",
                    },
                ]
            }
        },
    )

    customer_questions = next(topic for topic in rubric["topics"] if topic["id"] == "customer_questions")

    assert customer_questions["forced_by_open_questions"] is True
    assert "pricing tiers" in customer_questions["questions"][0]["question"].lower()


def test_generate_rubric_from_facets_ignores_legacy_confidence_keys() -> None:
    """Legacy field names in existing_confidence are dropped (no longer
    rolled into company_prompt_body) now that all prompts use block format."""
    service = _service()

    rubric = service.generate_rubric_from_facets(
        facets={
            "product": {"name": "Acme", "description": "Product description"},
        },
        existing_confidence={
            "conversation_flow": 0.88,
            "booking_instructions": 0.76,
        },
    )

    # Legacy keys are not in TEMPLATE_FIELDS, so they don't appear in
    # the result and don't boost company_prompt_body.
    assert "conversation_flow" not in rubric["initial_confidence"]
    assert "booking_instructions" not in rubric["initial_confidence"]
    # company_prompt_body comes only from facet extraction (product desc → 0.5)
    assert rubric["initial_confidence"]["company_prompt_body"] < 0.88
