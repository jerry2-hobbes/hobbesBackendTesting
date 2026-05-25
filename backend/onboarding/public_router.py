"""
Public Interview API Router.

Handles public-facing interview endpoints accessible without authentication.
The interview token acts as the access mechanism.
"""

import json
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from auth.session_dependency import get_session
from db.repositories.onboarding_repository import OnboardingRepository
from db.repositories.organization_repository import OrganizationRepository

from .schemas import (
    TopicSummary,
    InterviewEntryResponse,
    PublicInterviewerInfoResponse,
    PublicStartInterviewRequest,
    PublicStartInterviewResponse,
    PublicStartOrResumeRequest,
    PublicStartOrResumeResponse,
    PublicNavigateTopicRequest,
    PublicNavigateTopicResponse,
    InterviewMessageRequest,
    PublicCompleteInterviewResponse,
    PublicInterviewSummaryResponse,
    PublicGenerateReviewResponse,
    PublicUpdateReviewRequest,
    PublicUpdateReviewResponse,
    PublicConfirmReviewResponse,
    SidebarKnowledge,
    SaveCorrectionRequest,
    SaveCorrectionResponse,
)
from .services.interviewer_service import InterviewerService
from .services.interview_engine import AdaptiveInterviewEngine
from .services.interview_planner_service import InterviewPlannerService, COMPANY_PROMPT_FIELD, INTERVIEW_TOPICS
from .services.knowledge_profile_service import KnowledgeProfileService
from .services.summary_service import InterviewSummaryService
from .services.review_service import ReviewService
from .services.rubric_helpers import (
    build_focused_open_question_rubric,
    build_sidebar_for_interviewer,
    extract_topic_summaries,
)
from services.temporary_attachment_context_service import (
    MAX_FILES_PER_MESSAGE,
    TemporaryAttachmentContextService,
)

logger = logging.getLogger(__name__)

public_router = APIRouter(prefix="/api/public/interview", tags=["Public Interview"])
NO_OPEN_QUESTIONS_MESSAGE = (
    "There are no open interview questions right now. This training workspace is already up to date."
)


# ========================================
# HELPER ALIASES (back-compat)
# ========================================
#
# These helpers were moved to ``onboarding/services/rubric_helpers.py`` so
# non-router callers (notably ``GapTrainingService``) can use them without
# pulling in the router module. The underscore-prefixed names are preserved
# here as aliases to keep external imports — including existing tests in
# ``tests/onboarding/test_knowledge_profile_service.py`` — working.

_extract_topic_summaries = extract_topic_summaries
_build_sidebar_for_interviewer = build_sidebar_for_interviewer
_build_focused_open_question_rubric = build_focused_open_question_rubric


def _has_interview_topics(rubric: dict) -> bool:
    return bool((rubric or {}).get("topics") or [])


def _no_open_questions_start_response(*, sidebar_knowledge=None) -> PublicStartInterviewResponse:
    return PublicStartInterviewResponse(
        session_id=None,
        first_question=None,
        suggested_answers=[],
        suggestion_selection_type="single",
        total_topics=0,
        current_topic_index=0,
        topics=[],
        topic_confidence={},
        sidebar_knowledge=SidebarKnowledge(**sidebar_knowledge) if sidebar_knowledge else None,
        no_open_questions=True,
        message=NO_OPEN_QUESTIONS_MESSAGE,
    )


def _no_open_questions_start_or_resume_response(
    *, sidebar_knowledge=None
) -> PublicStartOrResumeResponse:
    return PublicStartOrResumeResponse(
        session_id=None,
        is_resumed=False,
        current_topic_index=0,
        total_topics=0,
        topics=[],
        topic_confidence={},
        entries=[],
        first_question=None,
        suggested_answers=[],
        suggestion_selection_type="single",
        sidebar_knowledge=SidebarKnowledge(**sidebar_knowledge) if sidebar_knowledge else None,
        no_open_questions=True,
        message=NO_OPEN_QUESTIONS_MESSAGE,
    )


async def _resolve_interviewer(token: str, db_session: AsyncSession):
    """Resolve token to an active interviewer, or raise 404."""
    repository = OnboardingRepository(db_session)
    interviewer = await repository.get_active_interviewer_by_token(token)
    if not interviewer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Interview not found or is no longer active"
        )
    if interviewer.processing_status != "completed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Interview is not yet ready"
        )
    return interviewer


async def _validate_session(
    token: str,
    session_id: UUID,
    db_session: AsyncSession
):
    """Validate that session belongs to the interviewer identified by token."""
    interviewer = await _resolve_interviewer(token, db_session)
    repository = OnboardingRepository(db_session)
    session = await repository.get_session_by_id(session_id)
    if not session or session.interviewer_id != interviewer.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found"
        )
    return interviewer, session


# ========================================
# PUBLIC ENDPOINTS
# ========================================

@public_router.get("/{token}", response_model=PublicInterviewerInfoResponse)
async def get_interview_info(
    token: str,
    db_session: AsyncSession = Depends(get_session)
):
    """Get public info about an interviewer to initialize the chat page."""
    interviewer = await _resolve_interviewer(token, db_session)

    rubric = interviewer.interview_rubric or {}
    total_topics = rubric.get("total_topics", 0)

    # Fetch org logo
    logo_url = None
    if interviewer.organization_id:
        org_repo = OrganizationRepository(db_session)
        org = await org_repo.get_by_id(str(interviewer.organization_id))
        if org:
            logo_url = org.logo_url

    return PublicInterviewerInfoResponse(
        name=interviewer.name,
        description=interviewer.description,
        logo_url=logo_url,
        total_topics=total_topics,
        topics=extract_topic_summaries(rubric),
    )


@public_router.post("/{token}/start", response_model=PublicStartInterviewResponse)
async def start_public_interview(
    token: str,
    request: PublicStartInterviewRequest = None,
    db_session: AsyncSession = Depends(get_session)
):
    """
    Start a new interview session for this token.

    Creates a new session, initializes the interview, and returns the first question.
    """
    interviewer = await _resolve_interviewer(token, db_session)
    repository = OnboardingRepository(db_session)

    # Get rubric info
    rubric = (
        build_focused_open_question_rubric(interviewer)
        if request and request.mode == "open_questions"
        else interviewer.interview_rubric or {}
    )
    total_topics = rubric.get("total_topics", 0)
    if not _has_interview_topics(rubric):
        sidebar_knowledge = build_sidebar_for_interviewer(interviewer, rubric)
        return _no_open_questions_start_response(sidebar_knowledge=sidebar_knowledge)

    # Create a new session linked to this interviewer
    session = await repository.create_session_for_interviewer(
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        interview_rubric=rubric,
        total_topics=total_topics,
        interviewee_name=request.interviewee_name if request else None,
        interviewee_email=request.interviewee_email if request else None,
        ingestion_batch_id=(
            interviewer.knowledge_profile.last_ingestion_batch_id
            if interviewer.knowledge_profile else None
        ),
    )
    await db_session.commit()

    # Start the interview and get the first question
    engine = AdaptiveInterviewEngine(db_session)
    try:
        result = await engine.start_interview(session.id)
        first_question = result.get("opening_message", "Hi! Let's get started.")
        suggested_answers = result.get("suggested_answers", [])
        suggestion_selection_type = result.get("suggestion_selection_type", "single")
    except Exception as e:
        logger.error(f"Failed to start interview: {e}")
        first_question = "Hi! I'm here to learn about your product. What does your company do?"
        suggested_answers = []
        suggestion_selection_type = "single"

    # Compute initial per-topic confidence
    updated_session = await repository.get_session_by_id(session.id)
    initial_field_conf = (updated_session.field_confidence or {}) if updated_session else {}
    topic_confidence = AdaptiveInterviewEngine.compute_topic_confidence(rubric, initial_field_conf)

    # Build sidebar knowledge from synthesis (no entries yet for a new session)
    sidebar_knowledge = build_sidebar_for_interviewer(interviewer, rubric)

    return PublicStartInterviewResponse(
        session_id=session.id,
        first_question=first_question,
        suggested_answers=suggested_answers,
        suggestion_selection_type=suggestion_selection_type,
        total_topics=total_topics,
        current_topic_index=0,
        topics=extract_topic_summaries(rubric),
        topic_confidence=topic_confidence,
        sidebar_knowledge=SidebarKnowledge(**sidebar_knowledge) if sidebar_knowledge else None,
    )


@public_router.post("/{token}/start-or-resume", response_model=PublicStartOrResumeResponse)
async def start_or_resume_interview(
    token: str,
    request: PublicStartOrResumeRequest,
    db_session: AsyncSession = Depends(get_session)
):
    """
    Start a new interview or resume an existing in-progress session.

    Looks up the most recent in-progress session for this email.
    If found, returns the full conversation history so the client can resume.
    If not found, creates a new session.
    """
    interviewer = await _resolve_interviewer(token, db_session)
    repository = OnboardingRepository(db_session)

    rubric = (
        build_focused_open_question_rubric(interviewer)
        if request.mode == "open_questions"
        else interviewer.interview_rubric or {}
    )
    total_topics = rubric.get("total_topics", 0)
    topic_summaries = extract_topic_summaries(rubric)

    email = request.email.strip().lower()

    # Check for a resumable in-progress session
    existing_session = None
    if request.mode != "open_questions":
        existing_session = await repository.get_resumable_session_by_email(
            interviewer_id=interviewer.id,
            email=email,
        )

    if existing_session:
        # Resume: load all conversation entries
        entries = await repository.get_entries_by_session(existing_session.id)

        field_conf = existing_session.field_confidence or {}
        topic_confidence = AdaptiveInterviewEngine.compute_topic_confidence(rubric, field_conf)

        entry_responses = [
            InterviewEntryResponse.model_validate(e) for e in entries
        ]

        # Find suggested answers and selection type from last interviewer entry
        suggested_answers = []
        suggestion_selection_type = "single"
        for e in reversed(entries):
            if e.speaker == "interviewer" and e.suggested_answers:
                suggested_answers = e.suggested_answers
                suggestion_selection_type = e.suggestion_selection_type or "single"
                break

        # Check if resuming into review phase
        is_reviewing = existing_session.phase == "reviewing"
        review_summaries = existing_session.review_summaries if is_reviewing else None

        # Build sidebar knowledge with accumulated entries + corrections
        sidebar_knowledge = build_sidebar_for_interviewer(
            interviewer, rubric,
            entries=entries,
            corrections=existing_session.corrections,
        )

        return PublicStartOrResumeResponse(
            session_id=existing_session.id,
            is_resumed=True,
            current_topic_index=existing_session.current_topic_index or 0,
            total_topics=total_topics,
            topics=topic_summaries,
            topic_confidence=topic_confidence,
            entries=entry_responses,
            first_question=None,
            suggested_answers=suggested_answers,
            suggestion_selection_type=suggestion_selection_type,
            is_reviewing=is_reviewing,
            review_summaries=review_summaries,
            sidebar_knowledge=SidebarKnowledge(**sidebar_knowledge) if sidebar_knowledge else None,
        )

    if not _has_interview_topics(rubric):
        sidebar_knowledge = build_sidebar_for_interviewer(interviewer, rubric)
        return _no_open_questions_start_or_resume_response(sidebar_knowledge=sidebar_knowledge)

    # No resumable session — create new
    session = await repository.create_session_for_interviewer(
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        interview_rubric=rubric,
        total_topics=total_topics,
        interviewee_name=request.name,
        interviewee_email=email,
        ingestion_batch_id=(
            interviewer.knowledge_profile.last_ingestion_batch_id
            if interviewer.knowledge_profile else None
        ),
    )
    await db_session.commit()

    engine = AdaptiveInterviewEngine(db_session)
    try:
        result = await engine.start_interview(session.id)
        first_question = result.get("opening_message", "Hi! Let's get started.")
        suggested_answers = result.get("suggested_answers", [])
        suggestion_selection_type = result.get("suggestion_selection_type", "single")
    except Exception as e:
        logger.error(f"Failed to start interview: {e}")
        first_question = "Hi! I'm here to learn about your product. What does your company do?"
        suggested_answers = []
        suggestion_selection_type = "single"

    updated_session = await repository.get_session_by_id(session.id)
    initial_field_conf = (updated_session.field_confidence or {}) if updated_session else {}
    topic_confidence = AdaptiveInterviewEngine.compute_topic_confidence(rubric, initial_field_conf)

    # Build sidebar knowledge from synthesis (no entries yet for a new session)
    sidebar_knowledge = build_sidebar_for_interviewer(interviewer, rubric)

    return PublicStartOrResumeResponse(
        session_id=session.id,
        is_resumed=False,
        current_topic_index=0,
        total_topics=total_topics,
        topics=topic_summaries,
        topic_confidence=topic_confidence,
        entries=[],
        first_question=first_question,
        suggested_answers=suggested_answers,
        suggestion_selection_type=suggestion_selection_type,
        sidebar_knowledge=SidebarKnowledge(**sidebar_knowledge) if sidebar_knowledge else None,
    )


@public_router.post("/{token}/sessions/{session_id}/respond-stream")
async def public_interview_respond_stream(
    token: str,
    session_id: UUID,
    request: InterviewMessageRequest,
    db_session: AsyncSession = Depends(get_session)
):
    """
    SSE streaming endpoint for interview responses.

    Event types: content, suggested_answers, progress, confidence_update,
                 topic_change, complete, error, done
    """
    interviewer, session = await _validate_session(token, session_id, db_session)

    if session.phase != "interviewing":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Session is not in interviewing phase (current: {session.phase})"
        )

    async def event_stream():
        """SSE event generator."""
        def sse(event: str, data: dict) -> bytes:
            lines = [f"event: {event}"]
            data_str = json.dumps(data, default=str)
            for ln in data_str.splitlines() or [""]:
                lines.append(f"data: {ln}")
            lines.append("")
            lines.append("")
            return ("\n".join(lines)).encode("utf-8")

        try:
            engine = AdaptiveInterviewEngine(db_session)

            async for event in engine.process_response_stream(
                session_id=session_id,
                user_response=request.content,
                skip_topic=request.skip_topic
            ):
                event_type = event.get("event_type", "content")
                event_data = event.get("data", {})
                yield sse(event_type, event_data)

            yield sse("done", {})

        except Exception as e:
            logger.error(f"Public interview stream error: {e}", exc_info=True)
            await db_session.rollback()
            yield sse("error", {"message": str(e)})
            yield sse("done", {})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )


@public_router.post("/{token}/sessions/{session_id}/respond-stream-with-attachments")
async def public_interview_respond_stream_with_attachments(
    token: str,
    session_id: UUID,
    request: Request,
    db_session: AsyncSession = Depends(get_session)
):
    """
    SSE streaming endpoint for interview responses with temporary attachments.

    Auth and phase checks intentionally happen before multipart parsing.
    """
    interviewer, session = await _validate_session(token, session_id, db_session)

    if session.phase != "interviewing":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Session is not in interviewing phase (current: {session.phase})"
        )

    form = await request.form(max_files=MAX_FILES_PER_MESSAGE + 1, max_fields=8)
    content = str(form.get("content") or "").strip()
    skip_topic_raw = str(form.get("skip_topic") or "false").strip().lower()
    skip_topic = skip_topic_raw in {"1", "true", "yes", "on"}
    files = [
        item
        for item in form.getlist("attachments")
        if hasattr(item, "read") and hasattr(item, "filename")
    ]

    if skip_topic and files:
        await form.close()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "attachments_not_allowed_for_skip",
                "message": "Attachments cannot be sent while skipping a topic.",
            },
        )

    if not content and not files:
        await form.close()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "empty_message",
                "message": "Send a message or attach a file.",
            },
        )

    try:
        attachment_bundle = await TemporaryAttachmentContextService().build_bundle(files)
    except Exception:
        await form.close()
        raise
    user_response = content or "Attached temporary context for this turn."

    async def event_stream():
        """SSE event generator."""
        def sse(event: str, data: dict) -> bytes:
            lines = [f"event: {event}"]
            data_str = json.dumps(data, default=str)
            for ln in data_str.splitlines() or [""]:
                lines.append(f"data: {ln}")
            lines.append("")
            lines.append("")
            return ("\n".join(lines)).encode("utf-8")

        try:
            engine = AdaptiveInterviewEngine(db_session)

            async for event in engine.process_response_stream(
                session_id=session_id,
                user_response=user_response,
                skip_topic=skip_topic,
                temporary_attachments=attachment_bundle,
            ):
                event_type = event.get("event_type", "content")
                event_data = event.get("data", {})
                yield sse(event_type, event_data)

            yield sse("done", {})

        except Exception as e:
            logger.error(f"Public interview attachment stream error: {e}", exc_info=True)
            await db_session.rollback()
            yield sse("error", {"message": str(e)})
            yield sse("done", {})
        finally:
            await attachment_bundle.release_capacity()
            await form.close()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )


@public_router.post(
    "/{token}/sessions/{session_id}/navigate",
    response_model=PublicNavigateTopicResponse
)
async def navigate_to_topic(
    token: str,
    session_id: UUID,
    request: PublicNavigateTopicRequest,
    db_session: AsyncSession = Depends(get_session)
):
    """
    Navigate to a specific topic by index.

    Allows users to jump to any topic (forward or back).
    Generates a new question for the target topic.
    """
    interviewer, session = await _validate_session(token, session_id, db_session)

    if session.phase != "interviewing":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Session is not in interviewing phase (current: {session.phase})"
        )

    engine = AdaptiveInterviewEngine(db_session)
    try:
        result = await engine.navigate_to_topic(session_id, request.topic_index)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )

    return PublicNavigateTopicResponse(
        session_id=session_id,
        question=result["question"],
        suggested_answers=result.get("suggested_answers", []),
        suggestion_selection_type=result.get("suggestion_selection_type", "single"),
        current_topic_index=result["current_topic_index"],
        total_topics=result["total_topics"],
        topic_name=result["topic_name"],
    )


@public_router.post(
    "/{token}/sessions/{session_id}/complete",
    response_model=PublicCompleteInterviewResponse
)
async def public_complete_interview(
    token: str,
    session_id: UUID,
    db_session: AsyncSession = Depends(get_session)
):
    """
    User-initiated interview completion.

    Generates a summary and marks the session as completed.
    Config generation is NOT triggered — it's a separate step.
    """
    interviewer, session = await _validate_session(token, session_id, db_session)

    if session.phase not in ("interviewing", "completed"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot complete session in phase: {session.phase}"
        )

    # If already completed, just return existing summary
    if session.phase == "completed" and session.summary:
        confidence = session.field_confidence or {}
        overall = AdaptiveInterviewEngine.compute_overall_confidence(
            session.interview_rubric or {},
            confidence,
        )
        return PublicCompleteInterviewResponse(
            session_id=session.id,
            summary=session.summary,
            overall_confidence=overall,
        )

    # Mark session as completed
    repository = OnboardingRepository(db_session)
    await repository.update_session_phase(session_id, "completed")

    # Generate summary
    summary_service = InterviewSummaryService(db_session)
    summary = await summary_service.generate_summary(
        session_id,
        interviewer_name=interviewer.name
    )
    profile_service = KnowledgeProfileService(db_session)
    await profile_service.merge_session_into_profile(
        session_id,
        merge_reason="session_completed",
    )

    # Calculate overall confidence
    updated_session = await repository.get_session_by_id(session_id)
    confidence = (updated_session.field_confidence or {}) if updated_session else {}
    overall = AdaptiveInterviewEngine.compute_overall_confidence(
        (updated_session.interview_rubric or {}) if updated_session else {},
        confidence,
    )

    # Centralized completion hook: mark any knowledge gaps linked to this
    # session as resolved with training-session attribution. Best-effort
    # + idempotent — see ``gap_resolution_hook`` for guarantees.
    # Defensive against future drift: today the platform-side modal goes
    # through review → confirm, but if a gap-driven session ever finishes
    # via this legacy path we still close the loop on the source gap.
    if updated_session is not None:
        from .services.gap_resolution_hook import resolve_linked_gaps_for_session
        await resolve_linked_gaps_for_session(updated_session, db_session)

    # Fire-and-forget: if this is the org's first interview, generate a draft
    # starter Evaluator from the freshly-merged training knowledge so the user
    # has something concrete to review on the Evaluators tab. The helper runs
    # all idempotency guards itself and never raises.
    from evals.first_evaluator_autogen import schedule_first_evaluator_autogen
    schedule_first_evaluator_autogen(
        organization_id=str(interviewer.organization_id),
        interviewer_id=str(interviewer.id),
        triggered_by_session_id=str(session_id),
        actor_user_id=(
            str(interviewer.created_by_user_id)
            if getattr(interviewer, "created_by_user_id", None)
            else None
        ),
    )

    return PublicCompleteInterviewResponse(
        session_id=session_id,
        summary=summary,
        overall_confidence=overall,
    )


@public_router.get(
    "/{token}/sessions/{session_id}/summary",
    response_model=PublicInterviewSummaryResponse
)
async def get_interview_summary(
    token: str,
    session_id: UUID,
    db_session: AsyncSession = Depends(get_session)
):
    """Get the interview summary (available after completion)."""
    _, session = await _validate_session(token, session_id, db_session)

    return PublicInterviewSummaryResponse(
        session_id=session.id,
        summary=session.summary,
        is_complete=session.phase == "completed",
    )


# ========================================
# REVIEW & VERIFY ENDPOINTS
# ========================================

@public_router.post(
    "/{token}/sessions/{session_id}/review",
    response_model=PublicGenerateReviewResponse
)
async def generate_review(
    token: str,
    session_id: UUID,
    db_session: AsyncSession = Depends(get_session)
):
    """
    Generate per-topic review summaries for the user to verify.

    Transitions session from 'interviewing' or 'completed' to 'reviewing' phase.
    """
    _, session = await _validate_session(token, session_id, db_session)

    if session.phase not in ("interviewing", "completed"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Can only generate review from interviewing or completed phase "
                f"(current: {session.phase})"
            ),
        )

    review_service = ReviewService(db_session)
    result = await review_service.generate_review_summaries(session_id)

    return PublicGenerateReviewResponse(**result)


@public_router.put(
    "/{token}/sessions/{session_id}/review",
    response_model=PublicUpdateReviewResponse
)
async def update_review_topic(
    token: str,
    session_id: UUID,
    request: PublicUpdateReviewRequest,
    db_session: AsyncSession = Depends(get_session)
):
    """
    Update a topic's summary with the user's correction.

    Only available during the 'reviewing' phase.
    """
    _, session = await _validate_session(token, session_id, db_session)

    if session.phase != "reviewing":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Can only edit review during reviewing phase (current: {session.phase})"
        )

    review_service = ReviewService(db_session)
    try:
        result = await review_service.process_review_edit(
            session_id, request.topic_id, request.edited_summary
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )

    return PublicUpdateReviewResponse(**result)


@public_router.post(
    "/{token}/sessions/{session_id}/review/confirm",
    response_model=PublicConfirmReviewResponse
)
async def confirm_review(
    token: str,
    session_id: UUID,
    db_session: AsyncSession = Depends(get_session)
):
    """
    Confirm all review summaries and complete the interview.

    Generates a final summary from the confirmed/edited summaries
    and transitions to 'completed' phase.
    """
    _, session = await _validate_session(token, session_id, db_session)

    if session.phase != "reviewing":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Can only confirm review during reviewing phase (current: {session.phase})"
        )

    review_service = ReviewService(db_session)
    result = await review_service.confirm_review(session_id)

    return PublicConfirmReviewResponse(**result)


@public_router.post("/{token}/sessions/{session_id}/review/back-to-chat")
async def back_to_chat(
    token: str,
    session_id: UUID,
    db_session: AsyncSession = Depends(get_session)
):
    """
    Return from review to the chat phase.

    Preserves review_summaries so edits can be restored on re-entry.
    """
    _, session = await _validate_session(token, session_id, db_session)

    if session.phase != "reviewing":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Can only go back to chat from reviewing phase (current: {session.phase})"
        )

    repository = OnboardingRepository(db_session)
    await repository.update_session(session_id, phase="interviewing")
    await db_session.commit()

    return {"session_id": str(session_id), "phase": "interviewing"}


# ========================================
# KNOWLEDGE SIDEBAR CORRECTIONS
# ========================================

@public_router.post(
    "/{token}/sessions/{session_id}/corrections",
    response_model=SaveCorrectionResponse,
)
async def save_correction(
    token: str,
    session_id: UUID,
    request: SaveCorrectionRequest,
    db_session: AsyncSession = Depends(get_session),
):
    """
    Save an inline correction to sidebar knowledge.

    Corrections are session-scoped overrides — they do NOT modify the
    interviewer's original synthesis.
    """
    _, session = await _validate_session(token, session_id, db_session)

    if session.phase not in ("interviewing", "reviewing"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot save corrections in phase: {session.phase}",
        )

    # Validate field_path is "section.field" format
    parts = request.field_path.split(".", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="field_path must be in 'section.field' format (e.g. 'company_profile.name')",
        )

    # Merge correction into existing corrections dict
    current_corrections = dict(session.corrections or {})
    current_corrections[request.field_path] = request.corrected_value

    repository = OnboardingRepository(db_session)
    await repository.update_session(session_id, corrections=current_corrections)
    await db_session.commit()

    return SaveCorrectionResponse(
        session_id=session_id,
        corrections=current_corrections,
    )
