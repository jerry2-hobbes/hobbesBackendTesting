from __future__ import annotations

import pytest
from pydantic import ValidationError

from onboarding.public_router import (
    _no_open_questions_start_or_resume_response,
    _no_open_questions_start_response,
)
from onboarding.schemas import (
    INTERVIEW_RESPONSE_MAX_CHARS,
    INTERVIEW_RESPONSE_TOO_LONG_MESSAGE,
    InterviewMessageRequest,
    ResolveOpenQuestionItem,
)


pytestmark = pytest.mark.unit


def test_interview_message_allows_response_at_character_limit() -> None:
    request = InterviewMessageRequest(content="a" * INTERVIEW_RESPONSE_MAX_CHARS)
    assert len(request.content) == INTERVIEW_RESPONSE_MAX_CHARS


def test_interview_message_rejects_response_above_character_limit() -> None:
    with pytest.raises(ValidationError) as exc:
        InterviewMessageRequest(content="a" * (INTERVIEW_RESPONSE_MAX_CHARS + 1))

    assert INTERVIEW_RESPONSE_TOO_LONG_MESSAGE in str(exc.value)


def test_admin_open_question_answer_uses_same_character_limit() -> None:
    item = ResolveOpenQuestionItem(
        question={"question": "How is pricing handled?"},
        answer="a" * INTERVIEW_RESPONSE_MAX_CHARS,
    )
    assert len(item.answer) == INTERVIEW_RESPONSE_MAX_CHARS

    with pytest.raises(ValidationError) as exc:
        ResolveOpenQuestionItem(
            question={"question": "How is pricing handled?"},
            answer="a" * (INTERVIEW_RESPONSE_MAX_CHARS + 1),
        )

    assert INTERVIEW_RESPONSE_TOO_LONG_MESSAGE in str(exc.value)


def test_empty_rubric_start_responses_do_not_require_session_id() -> None:
    start = _no_open_questions_start_response()
    start_or_resume = _no_open_questions_start_or_resume_response()

    assert start.session_id is None
    assert start.no_open_questions is True
    assert start.first_question is None
    assert start_or_resume.session_id is None
    assert start_or_resume.no_open_questions is True
    assert start_or_resume.entries == []
