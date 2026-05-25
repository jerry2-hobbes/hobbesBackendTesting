from prompt_optimizer.agents.rewriter_agent import RewriterAgent
from prompt_optimizer.schemas.models import ChangeAction, CorrectionOutput, PromptChange


def test_modify_change_uses_anchor_text_in_freeform_prompt():
    agent = RewriterAgent()
    original_prompt = (
        "## TEST_SECTION_A\n"
        "Hi there.\n"
        "## DISCOVERY FRAMEWORK\n"
        "Ask questions.\n"
        "## FAQ\n"
        "Answer clearly.\n"
    )

    result = agent.apply_changes(
        original_prompt,
        CorrectionOutput(
            changes=[
                PromptChange(
                    change_id="C1",
                    action=ChangeAction.MODIFY,
                    section_name="DISCOVERY",
                    section_header="## DISCOVERY FRAMEWORK",
                    anchor_text="Ask questions.",
                    new_text="Ask sharper qualification questions before pitching.",
                    rationale="Improve discovery depth.",
                )
            ],
            summary="Modify discovery block.",
        ),
    )

    assert "Ask sharper qualification questions before pitching." in result.updated_prompt
    assert "Ask questions." not in result.updated_prompt
    assert result.changes_applied == ["C1"]


def test_add_change_inserts_after_anchor_header_block():
    agent = RewriterAgent()
    original_prompt = (
        "## TEST_SECTION_A\n"
        "Hi there.\n"
        "## DISCOVERY FRAMEWORK\n"
        "Ask questions.\n"
        "## FAQ\n"
        "Answer clearly.\n"
    )

    result = agent.apply_changes(
        original_prompt,
        CorrectionOutput(
            changes=[
                PromptChange(
                    change_id="C1",
                    action=ChangeAction.ADD,
                    section_name="DISCOVERY",
                    section_header="## DISCOVERY FRAMEWORK",
                    anchor_header="## DISCOVERY FRAMEWORK",
                    insertion_position="after",
                    new_text="## TEST_SECTION_B\nUse one short customer example after fit is confirmed.",
                    rationale="Add a supporting proof block.",
                )
            ],
            summary="Add social proof.",
        ),
    )

    assert result.updated_prompt.index("## DISCOVERY FRAMEWORK") < result.updated_prompt.index("## TEST_SECTION_B")
    assert result.updated_prompt.index("## TEST_SECTION_B") < result.updated_prompt.index("## FAQ")
    assert result.changes_applied == ["C1"]


def test_remove_change_deletes_header_anchored_block():
    agent = RewriterAgent()
    original_prompt = (
        "## TEST_SECTION_A\n"
        "Hi there.\n"
        "## FAQ\n"
        "Answer clearly.\n"
        "## BOOKING\n"
        "Book the meeting.\n"
    )

    result = agent.apply_changes(
        original_prompt,
        CorrectionOutput(
            changes=[
                PromptChange(
                    change_id="C1",
                    action=ChangeAction.REMOVE,
                    section_name="FAQ",
                    section_header="## FAQ",
                    anchor_header="## FAQ",
                    rationale="Remove stale FAQ block.",
                )
            ],
            summary="Remove stale FAQ.",
        ),
    )

    assert "## FAQ" not in result.updated_prompt
    assert "Answer clearly." not in result.updated_prompt
    assert "## BOOKING" in result.updated_prompt
    assert result.changes_applied == ["C1"]
