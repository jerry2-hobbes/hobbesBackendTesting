from uuid import uuid4

from db.models.sales_agent import SalesAgent
from db.models.sales_agent_prompt_config import SalesAgentPromptConfig


def test_sales_agent_prompt_fields_proxy_to_prompt_config() -> None:
    agent = SalesAgent(name="Acme Agent", organization_id=uuid4())

    assert agent.tone == "professional"
    assert agent.use_all_videos is True
    assert agent.prompt_config is None

    agent.use_documentation = True
    agent.suggestion_instructions = "Keep one chip focused on ROI."
    agent.conversation_control_mode = "directive"

    assert agent.prompt_config is not None
    assert agent.prompt_config.use_documentation is True
    assert agent.prompt_config.suggestion_instructions == "Keep one chip focused on ROI."
    assert agent.prompt_config.conversation_control_mode == "directive"
    assert agent.suggestion_instructions == "Keep one chip focused on ROI."


def test_sales_agent_to_dict_reads_values_from_prompt_config() -> None:
    agent = SalesAgent(name="Acme Agent", organization_id=uuid4())
    agent.prompt_config = SalesAgentPromptConfig(
        company_name="Acme",
        tone="friendly",
        response_style="concise",
        conversation_control_mode="exploratory",
        suggestion_instructions="Keep one chip focused on implementation.",
    )

    data = agent.to_dict()

    assert data["company_name"] == "Acme"
    assert data["tone"] == "friendly"
    assert data["response_style"] == "concise"
    assert data["conversation_control_mode"] == "exploratory"
    assert data["suggestion_instructions"] == "Keep one chip focused on implementation."
