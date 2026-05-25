"""
Adaptive Interview Engine.

Conducts intelligent interviews to gather information for agent configuration.
Uses LLM to generate contextual questions, analyze responses, and track confidence.
"""

import os
import json
import logging
import asyncio
import re
from typing import Dict, Any, List, Optional, AsyncGenerator
from uuid import UUID
from difflib import SequenceMatcher
from anthropic import AsyncAnthropic

from sqlalchemy.ext.asyncio import AsyncSession
from services.langfuse_service import trace_generation, extract_anthropic_usage
from services.temporary_attachment_context_service import TemporaryAttachmentBundle

from db.repositories.onboarding_repository import OnboardingRepository
from db.models.onboarding_interviewer_session import OnboardingInterviewerSession
from db.models.onboarding_interviewer_entry import OnboardingInterviewerEntry
from .interview_planner_service import INTERVIEW_TOPICS, TEMPLATE_FIELDS

logger = logging.getLogger(__name__)


# Interview configuration constants
MAX_QUESTIONS_PER_TOPIC = 10
MIN_QUESTIONS_BEFORE_TRANSITION = 2
CONFIDENCE_THRESHOLD_FOR_TRANSITION = 0.7
CONSECUTIVE_NO_GAIN_LIMIT = 3
OVERALL_CONFIDENCE_THRESHOLD = 0.75

# Default model for interview interactions
INTERVIEW_MODEL = os.getenv("INTERVIEW_MODEL", "claude-sonnet-4-6")


class AdaptiveInterviewEngine:
    """
    Engine for conducting adaptive interviews to gather agent configuration data.

    The engine uses an LLM to:
    - Generate contextual questions based on knowledge gaps
    - Analyze user responses to extract structured insights
    - Update confidence scores for target fields
    - Decide when to transition between topics
    """

    def __init__(self, db_session: AsyncSession):
        """
        Initialize the interview engine.

        Args:
            db_session: SQLAlchemy async database session
        """
        self.db_session = db_session
        self.repository = OnboardingRepository(db_session)

        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY environment variable is required")
        self.client = AsyncAnthropic(api_key=api_key)

    async def start_interview(
        self,
        session_id: UUID
    ) -> Dict[str, Any]:
        """
        Start the interview phase for a session.

        Args:
            session_id: The onboarding session UUID

        Returns:
            Initial interview state with first question and suggested answers
        """
        logger.info(f"Starting interview for session {session_id}")

        session = await self.repository.get_session_by_id(
            session_id, include_interviewer=True
        )
        if not session:
            raise ValueError(f"Session {session_id} not found")

        rubric = session.interview_rubric or {}
        topics = rubric.get("topics", [])
        initial_confidence = rubric.get("initial_confidence", {})

        if not topics:
            raise ValueError("No interview topics available. Run asset processing first.")

        # Get first topic
        first_topic = topics[0]

        # Generate opening message and first question
        first_question = await self._generate_opening_question(
            session=session,
            topic=first_topic,
            initial_confidence=initial_confidence
        )

        # Generate suggested answer chips for the opening question
        suggestion_result = await self._generate_suggested_answers(
            session=session,
            topic=first_topic,
            question=first_question
        )
        suggested_answers = suggestion_result["suggestions"]
        selection_type = suggestion_result["selection_type"]

        # Store the interviewer's first message with suggestions
        entry = await self.repository.create_entry_with_suggestions(
            session_id=session_id,
            speaker="interviewer",
            content=first_question,
            topic_id=first_topic["id"],
            question_type="initial",
            suggested_answers=suggested_answers,
            suggestion_selection_type=selection_type,
        )
        await self.db_session.commit()

        return {
            "session_id": session_id,
            "phase": "interviewing",
            "current_topic_index": 0,
            "current_topic": first_topic,
            "total_topics": len(topics),
            "initial_confidence": initial_confidence,
            "opening_message": first_question,
            "first_question": first_question,
            "suggested_answers": suggested_answers,
            "suggestion_selection_type": selection_type,
            "entry_id": entry.id,
        }

    async def process_user_response(
        self,
        session_id: UUID,
        user_response: str,
        skip_topic: bool = False
    ) -> Dict[str, Any]:
        """
        Process a user's response and generate the next question or transition.

        Args:
            session_id: The onboarding session UUID
            user_response: The user's message content
            skip_topic: Whether the user wants to skip the current topic

        Returns:
            Response with next question, confidence updates, and state changes
        """
        logger.info(f"Processing response for session {session_id}")

        session = await self.repository.get_session_by_id(
            session_id, include_interviewer=True
        )
        if not session:
            raise ValueError(f"Session {session_id} not found")

        rubric = session.interview_rubric or {}
        topics = rubric.get("topics", [])
        current_index = session.current_topic_index or 0

        if current_index >= len(topics):
            return await self._complete_interview(session_id, session)

        current_topic = topics[current_index]

        # Store user's response
        user_entry = await self.repository.create_entry(
            session_id=session_id,
            speaker="user",
            content=user_response,
            topic_id=current_topic["id"],
            question_type=None
        )
        await self.db_session.commit()

        # Handle skip request
        if skip_topic:
            return await self._transition_to_next_topic(
                session_id=session_id,
                session=session,
                topics=topics,
                current_index=current_index,
                reason="user_skip"
            )

        # Get conversation history for this topic
        history = await self.repository.get_entries_by_session(
            session_id=session_id,
            topic_id=current_topic["id"]
        )

        # Analyze response and extract insights
        analysis = await self._analyze_response(
            session=session,
            topic=current_topic,
            user_response=user_response,
            history=history
        )

        # Update confidence scores
        confidence_updates = analysis.get("confidence_updates", {})
        if confidence_updates:
            await self._update_session_confidence(session_id, confidence_updates)

        # Update user entry with extracted insights
        user_entry.extracted_insights = analysis.get("insights", {})
        user_entry.confidence_updates = confidence_updates
        await self.db_session.commit()

        # Check if we should transition topics
        should_transition, reason = await self._should_transition_topic(
            session_id=session_id,
            session=session,
            topic=current_topic,
            history=history,
            confidence_updates=confidence_updates
        )

        if should_transition:
            return await self._transition_to_next_topic(
                session_id=session_id,
                session=session,
                topics=topics,
                current_index=current_index,
                reason=reason
            )

        # Generate follow-up question
        next_question = await self._generate_follow_up_question(
            session=session,
            topic=current_topic,
            history=history,
            analysis=analysis
        )

        # Store interviewer's response
        interviewer_entry = await self.repository.create_entry(
            session_id=session_id,
            speaker="interviewer",
            content=next_question,
            topic_id=current_topic["id"],
            question_type="follow_up"
        )
        await self.db_session.commit()

        return {
            "session_id": session_id,
            "next_question": next_question,
            "confidence_updates": confidence_updates,
            "insights": analysis.get("insights", {}),
            "current_topic_index": current_index,
            "current_topic": current_topic,
            "total_topics": len(topics),
            "is_complete": False,
            "entry_id": interviewer_entry.id,
        }

    async def process_response_stream(
        self,
        session_id: UUID,
        user_response: str,
        skip_topic: bool = False,
        temporary_attachments: Optional[TemporaryAttachmentBundle] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        Process response and stream the interviewer's reply.

        Args:
            session_id: The onboarding session UUID
            user_response: The user's message content
            skip_topic: Whether the user wants to skip

        Yields:
            SSE-compatible event dictionaries
        """
        logger.info(f"Processing streamed response for session {session_id}")

        session = await self.repository.get_session_by_id(
            session_id, include_interviewer=True
        )
        if not session:
            yield {"event_type": "error", "data": {"message": "Session not found"}}
            return

        rubric = session.interview_rubric or {}
        topics = rubric.get("topics", [])
        current_index = session.current_topic_index or 0

        # Check if interview is already complete
        if current_index >= len(topics):
            result = await self._complete_interview(session_id, session)
            yield {"event_type": "complete", "data": result}
            return

        current_topic = topics[current_index]

        # Store user's response
        user_entry = await self.repository.create_entry(
            session_id=session_id,
            speaker="user",
            content=user_response,
            topic_id=current_topic["id"],
            question_type=None
        )
        await self.db_session.commit()

        # Handle skip request
        if skip_topic:
            result = await self._transition_to_next_topic(
                session_id=session_id,
                session=session,
                topics=topics,
                current_index=current_index,
                reason="user_skip"
            )
            yield {"event_type": "topic_change", "data": result}
            return

        # Get conversation history
        history = await self.repository.get_entries_by_session(
            session_id=session_id,
            topic_id=current_topic["id"]
        )

        # Yield progress event
        yield {
            "event_type": "progress",
            "data": {
                "status": "analyzing",
                "current_topic_index": current_index,
                "total_topics": len(topics),
            }
        }

        # Analyze response
        analysis = await self._analyze_response(
            session=session,
            topic=current_topic,
            user_response=user_response,
            history=history,
            temporary_attachments=temporary_attachments,
        )

        confidence_updates = analysis.get("confidence_updates", {})
        if confidence_updates:
            await self._update_session_confidence(session_id, confidence_updates)

            # Fetch updated field confidence and compute per-topic scores
            updated_session = await self.repository.get_session_by_id(session_id)
            updated_field_conf = (updated_session.field_confidence or {}) if updated_session else {}
            topic_confidence = self.compute_topic_confidence(rubric, updated_field_conf)

            # Compute knowledge_delta for the sidebar
            new_insights = analysis.get("insights", {})
            knowledge_delta = None
            if new_insights:
                # Collect already-known insight fields from prior entries in this topic
                existing_fields = set()
                for h_entry in history:
                    if h_entry.id == user_entry.id:
                        continue
                    prior_insights = getattr(h_entry, "extracted_insights", None) or {}
                    existing_fields.update(prior_insights.keys())

                delta_new_insights = []
                updated_field_names = []
                for field, value in new_insights.items():
                    if not value:
                        continue
                    if field not in existing_fields:
                        delta_new_insights.append({
                            "field": field,
                            "value": value,
                            "source_entry_id": str(user_entry.id),
                        })
                    updated_field_names.append(field)

                if delta_new_insights or updated_field_names:
                    knowledge_delta = {
                        "topic_id": current_topic["id"],
                        "new_insights": delta_new_insights,
                        "updated_fields": updated_field_names,
                    }

            # Yield confidence update event with optional knowledge_delta
            event_data = {
                "updates": confidence_updates,
                "insights": new_insights,
                "topic_confidence": topic_confidence,
            }
            if knowledge_delta:
                event_data["knowledge_delta"] = knowledge_delta

            yield {
                "event_type": "confidence_update",
                "data": event_data,
            }

        # Update user entry
        user_entry.extracted_insights = analysis.get("insights", {})
        user_entry.confidence_updates = confidence_updates
        await self.db_session.commit()

        # Check transition
        should_transition, reason = await self._should_transition_topic(
            session_id=session_id,
            session=session,
            topic=current_topic,
            history=history,
            confidence_updates=confidence_updates
        )

        if should_transition:
            result = await self._transition_to_next_topic(
                session_id=session_id,
                session=session,
                topics=topics,
                current_index=current_index,
                reason=reason
            )
            if result.get("is_complete"):
                yield {"event_type": "complete", "data": result}
            else:
                yield {"event_type": "topic_change", "data": result}
                # Emit suggested answers for the new topic's question
                transition_suggestions = result.get("suggested_answers", [])
                if transition_suggestions:
                    yield {
                        "event_type": "suggested_answers",
                        "data": {
                            "suggestions": transition_suggestions,
                            "selection_type": result.get("suggestion_selection_type", "single"),
                        }
                    }
            return

        # Stream the follow-up question
        yield {
            "event_type": "progress",
            "data": {"status": "generating_question"}
        }

        full_response = ""
        async for chunk in self._stream_follow_up_question(
            session=session,
            topic=current_topic,
            history=history,
            analysis=analysis,
            temporary_attachments=temporary_attachments,
        ):
            full_response += chunk
            yield {
                "event_type": "content",
                "data": {"chunk": chunk}
            }

        # Generate suggested answer chips for the question
        suggestion_result = await self._generate_suggested_answers(
            session=session,
            topic=current_topic,
            question=full_response,
            recent_history=history,
        )
        suggested_answers = suggestion_result["suggestions"]
        selection_type = suggestion_result["selection_type"]

        if suggested_answers:
            yield {
                "event_type": "suggested_answers",
                "data": {"suggestions": suggested_answers, "selection_type": selection_type}
            }

        # Store the complete response with suggestions
        interviewer_entry = await self.repository.create_entry_with_suggestions(
            session_id=session_id,
            speaker="interviewer",
            content=full_response,
            topic_id=current_topic["id"],
            question_type="follow_up",
            suggested_answers=suggested_answers,
            suggestion_selection_type=selection_type,
        )
        await self.db_session.commit()

        # Final progress event
        yield {
            "event_type": "progress",
            "data": {
                "status": "ready",
                "current_topic_index": current_index,
                "total_topics": len(topics),
                "entry_id": str(interviewer_entry.id),
            }
        }

    async def _generate_opening_question(
        self,
        session: OnboardingInterviewerSession,
        topic: Dict[str, Any],
        initial_confidence: Dict[str, float],
        is_first_topic: bool = True,
        topic_history: Optional[List[OnboardingInterviewerEntry]] = None,
    ) -> str:
        """Generate the opening question for a topic.

        Args:
            session: The interview session.
            topic: The topic dict to generate a question for.
            initial_confidence: Initial confidence map from the rubric.
            is_first_topic: Whether this is the very first topic in the interview.
            topic_history: Prior conversation entries for this topic (used to
                avoid repeating already-answered questions when returning to a
                previously visited topic).
        """
        # Build context about the session
        rubric = session.interview_rubric or {}
        asset_summary = rubric.get("asset_summary", {})
        total_topics = len(rubric.get("topics", []))
        canonical_open_questions = rubric.get("canonical_open_questions") or []
        interviewer = getattr(session, "interviewer", None)
        profile = getattr(interviewer, "knowledge_profile", None)
        confirmed_topic_summaries = (getattr(profile, "knowledge_profile", {}) or {}) if profile else {}
        confirmed_topic_count = len(
            ((confirmed_topic_summaries or {}).get("confirmed_topic_summaries") or {})
        )

        system_prompt = self._build_interviewer_system_prompt(session)

        # Build context about already-asked questions and gathered insights
        # so the LLM doesn't repeat them when returning to a topic.
        already_covered_section = ""
        if topic_history:
            previous_questions = self._extract_interviewer_questions(topic_history)
            answered_insights: Dict[str, Any] = {}
            for entry in topic_history:
                if entry.speaker == "user" and entry.extracted_insights:
                    for field, value in entry.extracted_insights.items():
                        if value:
                            answered_insights[field] = value

            if previous_questions or answered_insights:
                parts = []
                if previous_questions:
                    q_list = "\n".join(f"- {q}" for q in previous_questions)
                    parts.append(f"QUESTIONS ALREADY ASKED IN THIS TOPIC (do NOT repeat or closely paraphrase these):\n{q_list}")
                if answered_insights:
                    parts.append(f"INSIGHTS ALREADY GATHERED FOR THIS TOPIC:\n{json.dumps(answered_insights, indent=2)}")
                already_covered_section = "\n\n".join(parts)

        if is_first_topic:
            if canonical_open_questions or confirmed_topic_count > 0:
                instructions = """Generate a direct follow-up opening for a continuing training conversation:
1. Do NOT say you reviewed their site, docs, or materials again
2. Do NOT explain the overall setup process again
3. At most, use a very short bridge like "Let's pick up one of the remaining gaps"
4. Go straight into the most specific unresolved question for this topic

Keep the preamble to 0-1 short clauses. The first question should do most of the work."""
            else:
                instructions = """Generate a short opening message (2-3 sentences max) that:
1. If you have context from their materials, mention it casually in one clause (e.g., "I've had a look at your site" or "I've reviewed what you shared") — don't summarize or describe their product back to them
2. Say you have a few questions to get their demo set up
3. Go straight into the first question

The question is the main event — keep the preamble to 1-2 sentences. Don't explain what Hobbes is or what the demo agent does — they already know. Don't mention topic counts or that they can come back later."""
        else:
            if already_covered_section:
                instructions = """Generate an opening for returning to a previously visited topic:
1. Briefly acknowledge we've covered some ground here already
2. Ask about something we HAVEN'T covered yet — focus on gaps
3. Do NOT repeat or closely paraphrase any question listed in QUESTIONS ALREADY ASKED

Keep it to 1-2 sentences. Be direct — don't re-explain the interview purpose."""
            else:
                instructions = """Generate an opening for a new topic:
1. Briefly introduce the topic
2. Ask the first question

Keep it to 1-2 sentences. Be direct — don't re-explain the interview purpose."""

        # Use remaining rubric questions (filtered by what's been asked)
        remaining_questions = self._get_remaining_topic_questions(
            topic, topic_history or []
        )

        user_prompt = f"""You are starting the interview to learn about someone's product and business.

CURRENT TOPIC: {topic['name']}
Topic Description: {topic['description']}
Target Fields to Fill: {', '.join(topic['target_fields'])}

CONTEXT FROM PROCESSED ASSETS:
{json.dumps(asset_summary, indent=2)}

INITIAL CONFIDENCE LEVELS:
{json.dumps({k: v for k, v in initial_confidence.items() if k in topic['target_fields']}, indent=2)}

SUGGESTED QUESTIONS (not yet asked):
{json.dumps([{"question": q} for q in remaining_questions], indent=2)}

{already_covered_section}

{instructions}"""

        response = await self.client.messages.create(
            model=INTERVIEW_MODEL,
            max_tokens=500,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}]
        )

        return response.content[0].text

    async def _analyze_response(
        self,
        session: OnboardingInterviewerSession,
        topic: Dict[str, Any],
        user_response: str,
        history: List[OnboardingInterviewerEntry],
        temporary_attachments: Optional[TemporaryAttachmentBundle] = None,
    ) -> Dict[str, Any]:
        """Analyze user response to extract insights and confidence updates."""
        system_prompt = """You are an expert at extracting structured information from conversational responses.
Your task is to analyze a user's response and extract relevant insights for configuring an AI sales agent.

Return a JSON object with:
1. "insights": Key information extracted, organized by field
2. "confidence_updates": Dictionary mapping field names to NEW confidence scores (0.0-1.0)
   - Only include fields where you found relevant information
   - Score based on how complete/useful the information is
   - 0.3-0.5 = partial information
   - 0.5-0.7 = good information
   - 0.7-0.9 = comprehensive information
3. "relevance_score": How relevant the response was to the questions asked (0.0-1.0)
4. "specificity_score": How specific/detailed the response was (0.0-1.0)
5. "suggested_follow_up": A brief note about what to explore further (or null if topic is covered)

IMPORTANT: Only return valid JSON, no other text."""

        # Build conversation context
        conversation = []
        for entry in history[-6:]:  # Last 6 entries for context
            role = "Assistant" if entry.speaker == "interviewer" else "User"
            conversation.append(f"{role}: {entry.content}")

        gap_context = self._format_gap_training_context(session)
        gap_context_section = (
            f"\n\nUSER-ATTACHED SOURCE FOR THIS GAP:\n{gap_context}"
            if gap_context else ""
        )
        attachment_section = self._build_temporary_attachment_text_section(temporary_attachments)

        user_prompt = f"""TOPIC: {topic['name']}
TARGET FIELDS: {', '.join(topic['target_fields'])}
EXTRACTION HINTS: {', '.join(topic.get('extraction_hints', []))}
{gap_context_section}

CONVERSATION:
{chr(10).join(conversation)}

{attachment_section}

Analyze the latest user response and extract relevant information."""
        message_content = self._build_anthropic_message_content(
            user_prompt,
            temporary_attachments,
        )

        response = await self.client.messages.create(
            model=INTERVIEW_MODEL,
            max_tokens=1000,
            system=system_prompt,
            messages=[{"role": "user", "content": message_content}]
        )

        raw_response = response.content[0].text
        logger.info("Received onboarding analysis response")

        result = self._extract_json_from_response(raw_response)

        if result is None:
            logger.warning("Failed to parse analysis response as JSON")
            result = {
                "insights": {},
                "confidence_updates": {},
                "relevance_score": 0.5,
                "specificity_score": 0.5,
                "suggested_follow_up": None
            }
        else:
            logger.info(f"Parsed analysis - confidence_updates: {result.get('confidence_updates', {})}")
            logger.info(f"Parsed analysis - relevance: {result.get('relevance_score')}, specificity: {result.get('specificity_score')}")

        trace_generation(
            name="onboarding-interview-analysis",
            model=INTERVIEW_MODEL,
            input={"topic": topic["id"], "target_fields": topic["target_fields"], "user_response": user_response[:500]},
            output={"confidence_updates": result.get("confidence_updates", {}), "relevance_score": result.get("relevance_score")},
            usage=extract_anthropic_usage(response),
            session_id=str(session.id),
            metadata={"topic_id": topic["id"]},
        )

        return result

    @staticmethod
    def _build_temporary_attachment_text_section(
        temporary_attachments: Optional[TemporaryAttachmentBundle],
    ) -> str:
        if not temporary_attachments or not temporary_attachments.has_context():
            return ""

        parts = [
            "TEMPORARY ATTACHMENT CONTEXT:",
            (
                "Use this context only for this turn. Raw attachment content is temporary; "
                "extract only durable business facts relevant to configuring the agent."
            ),
        ]

        text_context = temporary_attachments.text_context()
        if text_context:
            parts.append(text_context)

        if temporary_attachments.images:
            parts.append(
                f"{len(temporary_attachments.images)} temporary image(s) are attached."
            )

        if temporary_attachments.documents:
            parts.append(
                f"{len(temporary_attachments.documents)} temporary PDF document(s) are attached."
            )

        return "\n".join(parts)

    @staticmethod
    def _build_anthropic_message_content(
        user_prompt: str,
        temporary_attachments: Optional[TemporaryAttachmentBundle],
    ):
        if not temporary_attachments or not (
            temporary_attachments.images or temporary_attachments.documents
        ):
            return user_prompt

        content: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    "The following images/PDF documents are temporary context for this turn. "
                    "Do not quote raw text unless it is necessary to extract a concise business fact."
                ),
            }
        ]
        for image in temporary_attachments.images:
            content.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.media_type,
                    "data": image.base64_data,
                },
            })
        for document in temporary_attachments.documents:
            content.append({
                "type": "document",
                "source": {
                    "type": "base64",
                    "media_type": document.media_type,
                    "data": document.base64_data,
                },
            })
        content.append({"type": "text", "text": user_prompt})
        return content

    async def _generate_follow_up_question(
        self,
        session: OnboardingInterviewerSession,
        topic: Dict[str, Any],
        history: List[OnboardingInterviewerEntry],
        analysis: Dict[str, Any]
    ) -> str:
        """Generate a contextual follow-up question."""
        system_prompt = self._build_interviewer_system_prompt(session)
        current_confidence = session.field_confidence or {}
        user_prompt = self._build_follow_up_user_prompt(
            topic=topic,
            history=history,
            analysis=analysis,
            current_confidence=current_confidence,
        )

        response = await self.client.messages.create(
            model=INTERVIEW_MODEL,
            max_tokens=300,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}]
        )

        result_text = self._finalize_follow_up_question(
            generated_text=response.content[0].text,
            topic=topic,
            history=history,
            analysis=analysis,
        )

        trace_generation(
            name="onboarding-interview-followup",
            model=INTERVIEW_MODEL,
            input={"topic": topic["id"], "history_length": len(history)},
            output={"question": result_text[:300]},
            usage=extract_anthropic_usage(response),
            session_id=str(session.id),
            metadata={"topic_id": topic["id"]},
        )

        return result_text

    async def _stream_follow_up_question(
        self,
        session: OnboardingInterviewerSession,
        topic: Dict[str, Any],
        history: List[OnboardingInterviewerEntry],
        analysis: Dict[str, Any],
        temporary_attachments: Optional[TemporaryAttachmentBundle] = None,
    ) -> AsyncGenerator[str, None]:
        """Stream a follow-up question response."""
        system_prompt = self._build_interviewer_system_prompt(session)
        current_confidence = session.field_confidence or {}
        user_prompt = self._build_follow_up_user_prompt(
            topic=topic,
            history=history,
            analysis=analysis,
            current_confidence=current_confidence,
            temporary_attachments=temporary_attachments,
        )
        # Include the actual attachment blocks (images/PDF documents) so the reply can
        # read them — not just be told one is attached. Text attachments are already
        # inlined into user_prompt, so this only adds image/document content blocks.
        message_content = self._build_anthropic_message_content(
            user_prompt,
            temporary_attachments,
        )

        async with self.client.messages.stream(
            model=INTERVIEW_MODEL,
            max_tokens=300,
            system=system_prompt,
            messages=[{"role": "user", "content": message_content}]
        ) as stream:
            full_response = ""
            async for text in stream.text_stream:
                full_response += text

            final_text = self._finalize_follow_up_question(
                generated_text=full_response,
                topic=topic,
                history=history,
                analysis=analysis,
            )
            yield final_text

    def _build_follow_up_user_prompt(
        self,
        topic: Dict[str, Any],
        history: List[OnboardingInterviewerEntry],
        analysis: Dict[str, Any],
        current_confidence: Dict[str, float],
        temporary_attachments: Optional[TemporaryAttachmentBundle] = None,
    ) -> str:
        """Build the follow-up prompt with explicit anti-repetition context."""
        conversation = []
        for entry in history[-6:]:
            role = "Assistant" if entry.speaker == "interviewer" else "User"
            conversation.append(f"{role}: {entry.content}")

        previous_questions = self._extract_interviewer_questions(history)
        remaining_questions = self._get_remaining_topic_questions(topic, history)
        suggested_follow_up = analysis.get("suggested_follow_up", "")

        previous_questions_text = (
            "\n".join(f"- {question}" for question in previous_questions[-8:])
            if previous_questions else
            "- None yet"
        )
        remaining_questions_text = (
            "\n".join(f"- {question}" for question in remaining_questions[:8])
            if remaining_questions else
            "- No canonical rubric questions remain; ask the most specific unresolved clarification."
        )

        attachment_section = self._build_temporary_attachment_text_section(temporary_attachments)
        attachment_block = f"\n{attachment_section}\n" if attachment_section else ""
        attachment_rule = (
            "\n5. Naturally acknowledge the file/image the user attached this turn and build on its "
            "content; never claim there is no attachment"
            if attachment_section else ""
        )

        return f"""You are continuing an interview about: {topic['name']}

CONVERSATION SO FAR:
{chr(10).join(conversation)}

PREVIOUS INTERVIEWER QUESTIONS IN THIS TOPIC:
{previous_questions_text}

ANALYSIS OF LAST RESPONSE:
- Relevance: {analysis.get('relevance_score', 0.5):.1f}
- Specificity: {analysis.get('specificity_score', 0.5):.1f}
- Suggested follow-up: {suggested_follow_up or 'None'}

CURRENT CONFIDENCE FOR TARGET FIELDS:
{json.dumps({k: current_confidence.get(k, 0) for k in topic['target_fields']}, indent=2)}

REMAINING QUESTIONS FROM RUBRIC:
{remaining_questions_text}
{attachment_block}
Generate a natural follow-up question that:
1. Acknowledges or builds on what the user just shared
2. Explores an area where we still need more information
3. Feels conversational, not like an interrogation
4. Does NOT repeat or closely paraphrase any previous interviewer question in this topic{attachment_rule}

Keep it to 1-2 sentences. If the user's response was brief or unclear, gently probe for more detail."""

    def _finalize_follow_up_question(
        self,
        generated_text: str,
        topic: Dict[str, Any],
        history: List[OnboardingInterviewerEntry],
        analysis: Dict[str, Any],
    ) -> str:
        """Reject repetitive follow-up questions and fall back to a fresher prompt."""
        question = (generated_text or "").strip()
        if question and not self._is_question_repetitive(question, history):
            return question

        remaining_questions = self._get_remaining_topic_questions(topic, history)
        for candidate in remaining_questions:
            if not self._is_question_repetitive(candidate, history):
                return candidate

        suggested_follow_up = (analysis.get("suggested_follow_up") or "").strip()
        if suggested_follow_up:
            fallback = f"Just to clarify, {suggested_follow_up.rstrip('.?')}?"
            if not self._is_question_repetitive(fallback, history):
                return fallback

        return "What detail here is most important for the agent to get right when talking to prospects?"

    def _extract_interviewer_questions(
        self,
        history: List[OnboardingInterviewerEntry],
    ) -> List[str]:
        """Return interviewer questions already asked in this topic."""
        return [
            entry.content.strip()
            for entry in history
            if entry.speaker == "interviewer" and entry.content and entry.content.strip()
        ]

    def _get_remaining_topic_questions(
        self,
        topic: Dict[str, Any],
        history: List[OnboardingInterviewerEntry],
    ) -> List[str]:
        """Flatten canonical topic questions and remove ones already asked."""
        asked_questions = self._extract_interviewer_questions(history)
        rubric_questions: List[str] = []
        for item in topic.get("questions", []):
            question = (item or {}).get("question")
            if question:
                rubric_questions.append(question.strip())
            for follow_up in (item or {}).get("follow_ups", []):
                if follow_up:
                    rubric_questions.append(str(follow_up).strip())

        remaining: List[str] = []
        for question in rubric_questions:
            if self._is_question_repetitive(question, history):
                continue
            if any(
                self._normalize_question_text(question) == self._normalize_question_text(existing)
                for existing in remaining
            ):
                continue
            remaining.append(question)

        if remaining:
            return remaining

        # If everything is exhausted, still expose a de-duplicated canonical list.
        fallback: List[str] = []
        for question in rubric_questions:
            if any(
                self._normalize_question_text(question) == self._normalize_question_text(existing)
                for existing in fallback
            ):
                continue
            fallback.append(question)
        return fallback

    def _is_question_repetitive(
        self,
        candidate: str,
        history: List[OnboardingInterviewerEntry],
    ) -> bool:
        """Detect repeated or near-duplicate interviewer questions."""
        normalized_candidate = self._normalize_question_text(candidate)
        if not normalized_candidate:
            return False

        for asked in self._extract_interviewer_questions(history):
            normalized_asked = self._normalize_question_text(asked)
            if not normalized_asked:
                continue
            if normalized_candidate == normalized_asked:
                return True
            if normalized_candidate in normalized_asked or normalized_asked in normalized_candidate:
                return True
            similarity = SequenceMatcher(None, normalized_candidate, normalized_asked).ratio()
            if similarity >= 0.82:
                return True

        return False

    def _normalize_question_text(self, text: str) -> str:
        """Normalize question text for de-duplication comparisons."""
        normalized = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
        normalized = re.sub(r"\s+", " ", normalized).strip()
        return normalized

    async def _should_transition_topic(
        self,
        session_id: UUID,
        session: OnboardingInterviewerSession,
        topic: Dict[str, Any],
        history: List[OnboardingInterviewerEntry],
        confidence_updates: Dict[str, float]
    ) -> tuple[bool, str]:
        """
        Determine if we should transition to the next topic.

        Returns:
            Tuple of (should_transition, reason)
        """
        # Get current confidence for target fields
        current_confidence = session.field_confidence or {}
        target_fields = topic["target_fields"]

        # Check 0: Require a minimum number of interviewer questions before
        # allowing any automatic transition.  This prevents premature exits
        # when the initial confidence (from processed assets) is already high.
        topic_questions_asked = [e for e in history if e.speaker == "interviewer"]
        if len(topic_questions_asked) < MIN_QUESTIONS_BEFORE_TRANSITION:
            return False, ""

        # Check 1: All target fields at >= 0.7 confidence
        all_confident = all(
            current_confidence.get(f, 0) >= CONFIDENCE_THRESHOLD_FOR_TRANSITION
            for f in target_fields
        )
        if all_confident:
            return True, "confidence_threshold_met"

        # Check 2: Max questions per topic reached
        topic_entries = [e for e in history if e.speaker == "interviewer"]
        if len(topic_entries) >= MAX_QUESTIONS_PER_TOPIC:
            return True, "max_questions_reached"

        # Check 3: Consecutive no-gain responses
        # Look at recent entries for confidence updates
        recent_entries = await self.repository.get_entries_by_session(
            session_id=session_id,
            topic_id=topic["id"]
        )

        # Count consecutive no-gain responses
        no_gain_count = 0
        for entry in reversed(recent_entries):
            if entry.speaker == "user":
                updates = entry.confidence_updates or {}
                # Check if any relevant field gained confidence
                gained = any(
                    updates.get(f, 0) > 0.05
                    for f in target_fields
                )
                if not gained:
                    no_gain_count += 1
                else:
                    break

        if no_gain_count >= CONSECUTIVE_NO_GAIN_LIMIT:
            return True, "no_gain_limit_reached"

        return False, ""

    async def _transition_to_next_topic(
        self,
        session_id: UUID,
        session: OnboardingInterviewerSession,
        topics: List[Dict[str, Any]],
        current_index: int,
        reason: str
    ) -> Dict[str, Any]:
        """Handle transition to the next topic or complete the interview."""
        next_index = current_index + 1

        # Update session (committed atomically with entry creation below)
        await self.repository.update_session(
            session_id=session_id,
            current_topic_index=next_index
        )

        # Check if interview is complete
        if next_index >= len(topics):
            return await self._complete_interview(session_id, session)

        # Get next topic
        next_topic = topics[next_index]

        # Fetch any prior conversation history for the next topic so the
        # transition question avoids repeating already-answered questions.
        next_topic_history = await self.repository.get_entries_by_session(
            session_id=session_id,
            topic_id=next_topic["id"]
        )

        # Generate transition message and first question for new topic
        transition_message = await self._generate_transition_message(
            session=session,
            previous_topic=topics[current_index],
            next_topic=next_topic,
            reason=reason,
            next_topic_history=next_topic_history,
        )

        # Generate suggested answers for the transition question
        suggestion_result = await self._generate_suggested_answers(
            session=session,
            topic=next_topic,
            question=transition_message
        )
        suggested_answers = suggestion_result["suggestions"]
        selection_type = suggestion_result["selection_type"]

        # Store transition message with suggestions
        entry = await self.repository.create_entry_with_suggestions(
            session_id=session_id,
            speaker="interviewer",
            content=transition_message,
            topic_id=next_topic["id"],
            question_type="transition",
            suggested_answers=suggested_answers,
            suggestion_selection_type=selection_type,
        )
        await self.db_session.commit()

        return {
            "session_id": session_id,
            "next_question": transition_message,
            "suggested_answers": suggested_answers,
            "suggestion_selection_type": selection_type,
            "current_topic_index": next_index,
            "current_topic": next_topic,
            "total_topics": len(topics),
            "transition_reason": reason,
            "is_complete": False,
            "entry_id": entry.id,
        }

    async def _generate_transition_message(
        self,
        session: OnboardingInterviewerSession,
        previous_topic: Dict[str, Any],
        next_topic: Dict[str, Any],
        reason: str,
        next_topic_history: Optional[List[OnboardingInterviewerEntry]] = None,
    ) -> str:
        """Generate a natural transition between topics."""
        system_prompt = self._build_interviewer_system_prompt(session)

        current_confidence = session.field_confidence or {}

        # Build context about what was already asked/answered in the next topic
        already_covered_section = ""
        if next_topic_history:
            previous_questions = self._extract_interviewer_questions(next_topic_history)
            if previous_questions:
                q_list = "\n".join(f"- {q}" for q in previous_questions)
                already_covered_section = f"\n\nQUESTIONS ALREADY ASKED IN '{next_topic['name']}' (do NOT repeat or closely paraphrase these):\n{q_list}"

        # Pick the first remaining (not-yet-asked) rubric question
        remaining_questions = self._get_remaining_topic_questions(
            next_topic, next_topic_history or []
        )
        first_suggested = (
            remaining_questions[0]
            if remaining_questions
            else "General exploration"
        )

        user_prompt = f"""You are transitioning between interview topics.

PREVIOUS TOPIC: {previous_topic['name']}
Transition Reason: {reason}
Confidence achieved: {[f"{f}: {current_confidence.get(f, 0):.1f}" for f in previous_topic['target_fields']]}

NEXT TOPIC: {next_topic['name']}
Description: {next_topic['description']}
First suggested question: {first_suggested}{already_covered_section}

Generate a brief, natural transition that:
1. Briefly wraps up the previous topic (one short acknowledgment, no effusive thanks)
2. Introduces the new topic
3. Asks a question that has NOT been asked before in this topic

Keep it to 2-3 sentences total."""

        response = await self.client.messages.create(
            model=INTERVIEW_MODEL,
            max_tokens=400,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}]
        )

        result_text = response.content[0].text

        trace_generation(
            name="onboarding-interview-transition",
            model=INTERVIEW_MODEL,
            input={"previous_topic": previous_topic["id"], "next_topic": next_topic["id"], "reason": reason},
            output={"message": result_text[:400]},
            usage=extract_anthropic_usage(response),
            session_id=str(session.id),
            metadata={"transition_reason": reason},
        )

        return result_text

    async def _complete_interview(
        self,
        session_id: UUID,
        session: OnboardingInterviewerSession
    ) -> Dict[str, Any]:
        """Handle interview completion."""
        logger.info(f"Completing interview for session {session_id}")

        # Calculate overall confidence
        confidence = session.field_confidence or {}
        overall = self.compute_overall_confidence(session.interview_rubric or {}, confidence)

        # Generate completion message
        completion_message = await self._generate_completion_message(session)

        # Mark session completed and store completion message in one transaction.
        await self.repository.update_session_phase(session_id, "completed")
        await self.repository.create_entry(
            session_id=session_id,
            speaker="interviewer",
            content=completion_message,
            topic_id="completion",
            question_type="completion"
        )
        await self.db_session.commit()

        return {
            "session_id": session_id,
            "is_complete": True,
            "overall_confidence": overall,
            "field_confidence": confidence,
            "completion_message": completion_message,
        }

    async def _generate_completion_message(
        self,
        session: OnboardingInterviewerSession
    ) -> str:
        """Generate a completion message summarizing the interview."""
        confidence = session.field_confidence or {}
        overall = self.compute_overall_confidence(session.interview_rubric or {}, confidence)

        high_conf = [f for f, c in confidence.items() if c >= 0.7]
        low_conf = [f for f, c in confidence.items() if c < 0.5]

        system_prompt = self._build_interviewer_system_prompt(session)

        user_prompt = f"""The interview is complete. Generate a brief closing message.

OVERALL CONFIDENCE: {overall:.1%}
HIGH CONFIDENCE FIELDS ({len(high_conf)}): {', '.join(high_conf[:5])}...
LOW CONFIDENCE FIELDS ({len(low_conf)}): {', '.join(low_conf[:5])}...

The message should:
1. Thank them for their time (one sentence, not effusive)
2. Let them know their responses will be used to build their demo agent
3. Mention they can come back and update their answers anytime

Keep it to 2-3 sentences. Be direct, not performative."""

        response = await self.client.messages.create(
            model=INTERVIEW_MODEL,
            max_tokens=300,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}]
        )

        return response.content[0].text

    async def _generate_suggested_answers(
        self,
        session: OnboardingInterviewerSession,
        topic: Dict[str, Any],
        question: str,
        recent_history: Optional[List] = None,
    ) -> Dict[str, Any]:
        """
        Generate 2-4 suggested answer chips for a question.

        These appear as clickable pill buttons in the chat UI so the interviewee
        can quickly respond without typing.

        Args:
            session: The interview session
            topic: Current topic dict
            question: The interviewer's question to generate suggestions for
            recent_history: Recent conversation entries for context (last 5 used)

        Returns:
            Dict with "suggestions" (list of strings) and "selection_type" ("single" or "multi")
        """
        # Build context from the interviewer's extracted content
        interviewer_context = ""
        if session.interviewer:
            profile_payload = (
                session.interviewer.knowledge_profile.knowledge_profile
                if getattr(session.interviewer, "knowledge_profile", None) else {}
            ) or {}
            facets = profile_payload.get("resolved_facets") or session.interviewer.facets or {}
            product = facets.get("product", {})
            if product.get("name"):
                interviewer_context += f"Company/Product: {product['name']}\n"
            if product.get("description"):
                interviewer_context += f"Description: {product['description'][:200]}\n"
            features = facets.get("features", [])
            if features:
                feature_names = [f.get("name", str(f)) if isinstance(f, dict) else str(f) for f in features[:5]]
                interviewer_context += f"Known features: {', '.join(feature_names)}\n"
            value_props = facets.get("value_propositions", [])
            if value_props:
                vp_stmts = [vp.get("statement", str(vp)) if isinstance(vp, dict) else str(vp) for vp in value_props[:3]]
                interviewer_context += f"Value propositions: {'; '.join(vp_stmts)}\n"
            use_cases = facets.get("use_cases", [])
            if use_cases:
                uc_summaries = [uc.get("scenario", str(uc)) if isinstance(uc, dict) else str(uc) for uc in use_cases[:3]]
                interviewer_context += f"Use cases: {'; '.join(uc_summaries)}\n"

        # Build recent conversation context (last 5 messages)
        history_text = ""
        if recent_history:
            last_messages = recent_history[-5:]
            for entry in last_messages:
                role = "User" if entry.speaker == "user" else "Interviewer"
                content = entry.content[:150] if entry.content else ""
                history_text += f"{role}: {content}\n"

        system_prompt = """You are generating suggested answer options for an interview question.
Generate 2-4 short, natural-sounding answer options that the interviewee might choose.

Rules:
- Each answer should be 3-15 words
- Answers should cover different possible responses
- Make them feel natural, not robotic
- Include a mix of specific and general options
- If the question is about the product, use any known context to make suggestions relevant
- Consider the recent conversation when generating suggestions. If the user has indicated
  they want to provide specific information (e.g., "I'll share that", "I have something in mind",
  "Let me type it out"), return an empty suggestions array — the user is about to give
  free-form input and suggestions would be in the way.
- This is a text-only chat. Never suggest screen sharing, file uploads, video calls, or
  other actions that aren't possible via typing. Suggestions should be things the user
  can say or describe in text.
- Determine whether the question allows MULTIPLE answers to be selected at once, or just ONE.
  Use "multi" when the question asks about lists, pain points, features, qualifying questions, objections, etc.
  Use "single" when there is one clear answer (company name, product category, yes/no, etc.)
- Return ONLY a JSON object with this shape, nothing else:
  {"suggestions": ["Option A", "Option B", ...], "selection_type": "single" or "multi"}

Example (single): {"suggestions": ["We focus on enterprise B2B", "It's self-serve SaaS", "We sell to SMBs"], "selection_type": "single"}
Example (multi): {"suggestions": ["Slow deal cycles", "Too many manual steps", "No visibility into pipeline", "Reps juggle too many tools"], "selection_type": "multi"}
Example (no suggestions needed): {"suggestions": [], "selection_type": "single"}"""

        conversation_section = f"RECENT CONVERSATION:\n{history_text}\n" if history_text else ""
        gap_context = self._format_gap_training_context(session)
        gap_context_section = (
            f"\nUSER-ATTACHED SOURCE FOR THIS GAP:\n{gap_context}\n"
            if gap_context else ""
        )

        user_prompt = f"""{conversation_section}CURRENT INTERVIEWER QUESTION: {question}

TOPIC: {topic['name']}
{f"PRODUCT CONTEXT: {interviewer_context}" if interviewer_context else ""}
{gap_context_section}

Generate suggested answer options as a JSON object with "suggestions" and "selection_type"."""

        try:
            response = await self.client.messages.create(
                model=INTERVIEW_MODEL,
                max_tokens=400,
                system=system_prompt,
                messages=[{"role": "user", "content": user_prompt}]
            )

            raw = response.content[0].text.strip()
            parsed = self._extract_json_from_response(raw)

            # New format: {"suggestions": [...], "selection_type": "single"|"multi"}
            if isinstance(parsed, dict) and "suggestions" in parsed:
                suggestions = parsed["suggestions"]
                if isinstance(suggestions, list) and all(isinstance(s, str) for s in suggestions):
                    selection_type = parsed.get("selection_type", "single")
                    if selection_type not in ("single", "multi"):
                        selection_type = "single"
                    return {
                        "suggestions": suggestions[:4],
                        "selection_type": selection_type,
                    }

            # Fallback: bare array (backward compat with older model responses)
            if isinstance(parsed, list) and all(isinstance(s, str) for s in parsed):
                return {"suggestions": parsed[:4], "selection_type": "single"}

            # Fallback: dict with array values but no "suggestions" key
            if isinstance(parsed, dict):
                for v in parsed.values():
                    if isinstance(v, list) and all(isinstance(s, str) for s in v):
                        return {"suggestions": v[:4], "selection_type": "single"}

            logger.warning(f"Unexpected suggested answers format: {raw[:200]}")
            return {"suggestions": [], "selection_type": "single"}

        except Exception as e:
            logger.warning(f"Failed to generate suggested answers: {e}")
            return {"suggestions": [], "selection_type": "single"}

    async def complete_interview_early(
        self,
        session_id: UUID
    ) -> Dict[str, Any]:
        """
        Handle user-initiated early interview completion.

        Called when the user clicks "Complete" before all topics are exhausted.
        """
        session = await self.repository.get_session_by_id(session_id)
        if not session:
            raise ValueError(f"Session {session_id} not found")

        return await self._complete_interview(session_id, session)

    async def navigate_to_topic(
        self,
        session_id: UUID,
        topic_index: int
    ) -> Dict[str, Any]:
        """
        Navigate to a specific topic by index.

        Allows jumping forward or backward. Generates a contextual question
        for the target topic that avoids repeating already-answered questions.
        """
        session = await self.repository.get_session_by_id(
            session_id, include_interviewer=True
        )
        if not session:
            raise ValueError(f"Session {session_id} not found")

        rubric = session.interview_rubric or {}
        topics = rubric.get("topics", [])

        if topic_index < 0 or topic_index >= len(topics):
            raise ValueError(
                f"Topic index {topic_index} out of range (0-{len(topics) - 1})"
            )

        target_topic = topics[topic_index]

        # Fetch any prior conversation history for this topic so we don't
        # repeat questions the user has already answered.
        topic_history = await self.repository.get_entries_by_session(
            session_id=session_id,
            topic_id=target_topic["id"]
        )

        # Update session's current topic index (committed atomically with entry creation below)
        await self.repository.update_session(
            session_id=session_id,
            current_topic_index=topic_index
        )

        # Generate a question for this topic (not first topic — skip purpose framing)
        question = await self._generate_opening_question(
            session=session,
            topic=target_topic,
            initial_confidence=rubric.get("initial_confidence", {}),
            is_first_topic=False,
            topic_history=topic_history,
        )

        # Generate suggested answers
        suggestion_result = await self._generate_suggested_answers(
            session=session,
            topic=target_topic,
            question=question,
            recent_history=topic_history,
        )
        suggested_answers = suggestion_result["suggestions"]
        selection_type = suggestion_result["selection_type"]

        # Store the entry
        await self.repository.create_entry_with_suggestions(
            session_id=session_id,
            speaker="interviewer",
            content=question,
            topic_id=target_topic["id"],
            question_type="transition",
            suggested_answers=suggested_answers,
            suggestion_selection_type=selection_type,
        )
        await self.db_session.commit()

        return {
            "question": question,
            "suggested_answers": suggested_answers,
            "suggestion_selection_type": selection_type,
            "current_topic_index": topic_index,
            "total_topics": len(topics),
            "topic_name": target_topic.get("name", f"Topic {topic_index + 1}"),
        }

    async def _update_session_confidence(
        self,
        session_id: UUID,
        updates: Dict[str, float]
    ) -> None:
        """Update session confidence with new values."""
        logger.info(f"Updating confidence for session {session_id} with updates: {updates}")

        # Lock the session row so concurrent confidence updates serialize.
        session = await self.repository.get_session_by_id(session_id, for_update=True)
        if not session:
            logger.warning(f"Session {session_id} not found for confidence update")
            return

        current = dict(session.field_confidence or {})
        changes = []

        for field, new_score in updates.items():
            if field not in TEMPLATE_FIELDS:
                logger.warning(f"Field '{field}' not in TEMPLATE_FIELDS, skipping")
                continue

            current_score = current.get(field, 0.0)

            # Apply diminishing returns
            if new_score > current_score:
                delta = (new_score - current_score) * (1.0 - (current_score ** 2))
                new_value = min(1.0, current_score + delta)
                changes.append(f"{field}: {current_score:.2f} -> {new_value:.2f} (delta: {delta:.2f})")
                current[field] = new_value
            else:
                # Take the higher value
                current[field] = max(current_score, new_score)
                if new_score <= current_score:
                    changes.append(f"{field}: {current_score:.2f} (no change, new={new_score:.2f})")

        if changes:
            logger.info(f"Confidence changes applied: {changes}")
        else:
            logger.info("No confidence changes to apply")

        session.field_confidence = current
        await self.db_session.flush()
        await self.db_session.commit()

    @staticmethod
    def compute_topic_confidence(rubric: dict, field_confidence: dict) -> Dict[str, float]:
        """Compute average confidence per topic from per-field confidence."""
        result = {}
        for topic in rubric.get("topics", []):
            fields = topic.get("target_fields", [])
            if fields:
                scores = [field_confidence.get(f, 0.0) for f in fields]
                result[topic["id"]] = round(sum(scores) / len(scores), 3)
            else:
                result[topic["id"]] = 0.0
        return result

    @staticmethod
    def compute_overall_confidence(rubric: dict, field_confidence: dict) -> float:
        """Compute overall confidence from active rubric topics.

        Falls back to the legacy all-field average for sessions without a
        rubric, which preserves behavior for older/incomplete records.
        """
        confidence = field_confidence or {}
        topics = (rubric or {}).get("topics", []) if isinstance(rubric, dict) else []

        if topics:
            topic_confidence = AdaptiveInterviewEngine.compute_topic_confidence(
                rubric,
                confidence,
            )
            scores = [
                score
                for score in topic_confidence.values()
                if isinstance(score, (int, float))
            ]
            return sum(scores) / len(scores) if scores else 0.0

        scores = [
            float(score)
            for score in confidence.values()
            if isinstance(score, (int, float))
        ]
        return sum(scores) / len(scores) if scores else 0.0

    def _format_gap_training_context(
        self,
        session: Optional[OnboardingInterviewerSession],
    ) -> str:
        """Return bounded source context for gap-training sessions only."""
        if not session:
            return ""
        rubric = session.interview_rubric or {}
        context = rubric.get("gap_training_context") or {}
        sources = context.get("sources") or context.get("assets") or []
        if not isinstance(sources, list) or not sources:
            return ""

        lines: list[str] = []
        for source in sources[:1]:
            if not isinstance(source, dict):
                continue
            source_type = str(source.get("source_type") or "knowledge_asset").strip()
            title = str(source.get("title") or "Untitled source").strip()

            if source_type == "video_segment":
                video_title = str(source.get("video_title") or "").strip()
                start_time = source.get("start_time")
                end_time = source.get("end_time")
                timestamp = (
                    f" [{start_time:.1f}s-{end_time:.1f}s]"
                    if isinstance(start_time, (int, float))
                    and isinstance(end_time, (int, float))
                    else ""
                )
                parenthetical = (
                    f"video segment from {video_title}{timestamp}"
                    if video_title
                    else f"video segment{timestamp}"
                )
                lines.append(f"Source: {title} ({parenthetical})")

                description = str(source.get("description") or "").strip()
                if description:
                    lines.append(f"Description: {description[:1000]}")

                transcript = str(source.get("speech_transcript") or "").strip()
                if transcript:
                    lines.append(f"Transcript:\n{transcript[:6000]}")

                visual_description = str(source.get("visual_description") or "").strip()
                if visual_description:
                    lines.append(f"Visual context:\n{visual_description[:3000]}")

                scene_text = str(source.get("scene_text") or "").strip()
                if scene_text:
                    lines.append(f"On-screen text:\n{scene_text[:3000]}")

                ai_context = str(source.get("ai_context") or "").strip()
                if ai_context:
                    lines.append(f"AI context:\n{ai_context[:3000]}")
                continue

            asset_type = str(source.get("type") or "knowledge_asset").strip()
            lines.append(f"Source: {title} ({asset_type})")

            summary = str(source.get("summary") or "").strip()
            if summary:
                lines.append(f"Summary: {summary[:1000]}")

            facets = source.get("facets")
            if facets:
                lines.append(
                    "Extracted facets:\n"
                    + json.dumps(facets, indent=2, ensure_ascii=False)[:3000]
                )

            source_context = source.get("context")
            if source_context:
                lines.append(
                    "Source context:\n"
                    + json.dumps(source_context, indent=2, ensure_ascii=False)[:6000]
                )

        if not lines:
            return ""
        return "\n".join(lines)

    def _build_interviewer_system_prompt(
        self,
        session: Optional[OnboardingInterviewerSession] = None
    ) -> str:
        """Build the system prompt for the interviewer persona."""
        base_prompt = """You are Hobbes, an AI assistant helping someone set up their custom Hobbes demo agent.

About Hobbes: Hobbes is an agentic demo platform. It runs autonomous, conversational product demos for prospects on demand — presenting their content, navigating questions, and positioning their product the way their best sales rep would. The agent you're helping them build will be the one running those demos.

You're interviewing them to understand their product, customers, and business so the demo agent can represent them accurately and effectively.

Your tone:
- Warm but grounded — like a knowledgeable colleague, not a salesperson
- Direct and clear, no filler or fluff
- Never gush or over-praise their materials (no "I really love..." or "That's a great...")
- No exclamation marks unless the user uses them first

Your communication style:
- Ask one question at a time
- Keep responses concise (1-3 sentences)
- Don't use bullet points in conversation
- Acknowledge what they share briefly, then move forward
- Sound natural, not performative

Important: This is a text-only conversation. The user can only type text responses — no screen sharing, file uploads, video calls, or real-time collaboration. If you need information about a document, ask them to describe or paste the relevant parts."""

        # Add context from interviewer's extracted content if available
        if session and session.interviewer:
            interviewer = session.interviewer
            profile = interviewer.knowledge_profile
            synthesis = interviewer.synthesis

            if profile and profile.knowledge_profile:
                profile_context = self._build_knowledge_profile_context(profile.knowledge_profile)
                if profile_context:
                    base_prompt += "\n\nCANONICAL KNOWLEDGE ALREADY CONFIRMED FROM PRIOR INTERVIEWS:\n"
                    base_prompt += profile_context
                if profile.confidence_by_area:
                    base_prompt += "\n\nAREAS WE ALREADY UNDERSTAND WELL:\n"
                    base_prompt += json.dumps(profile.confidence_by_area, indent=2)

            if synthesis:
                # Use the synthesized understanding (much richer than raw facets)
                base_prompt += "\n\nSYNTHESIZED UNDERSTANDING OF THE INTERVIEWEE'S BUSINESS:\n"
                base_prompt += json.dumps(synthesis, indent=2)

                # Add confidence context so interviewer knows what to focus on
                confidence = synthesis.get("confidence_assessment", {})
                if confidence.get("unknown"):
                    base_prompt += "\n\nKEY GAPS TO EXPLORE IN THIS INTERVIEW:\n"
                    base_prompt += "\n".join(f"- {gap}" for gap in confidence["unknown"])
                if confidence.get("conflicts"):
                    base_prompt += "\n\nCONFLICTS TO CLARIFY:\n"
                    for c in confidence["conflicts"]:
                        if isinstance(c, dict):
                            base_prompt += f"- {c.get('topic', '?')}: {c.get('question_to_ask', str(c))}\n"
                        else:
                            base_prompt += f"- {c}\n"

                base_prompt += "\n\nUse this synthesized understanding to ask informed, specific questions. Focus on the gaps and conflicts identified above — those are the highest-value areas to explore."
            else:
                # Fallback to raw facets for older interviewers without synthesis
                base_prompt += self._build_facets_context(interviewer)

        gap_context = self._format_gap_training_context(session)
        if gap_context:
            base_prompt += "\n\nUSER-ATTACHED SOURCE FOR THIS GAP:\n"
            base_prompt += gap_context
            base_prompt += (
                "\n\nUse this source as additional context for this gap-specific "
                "training session. Ask about missing details, contradictions, or "
                "how the agent should apply the source; do not ask the user to "
                "upload or share the same source again."
            )

        return base_prompt

    def _build_knowledge_profile_context(self, knowledge_profile: Dict[str, Any]) -> str:
        """Build a compact context block from canonical cross-session knowledge."""
        sections = []

        confirmed = knowledge_profile.get("confirmed_topic_summaries", {})
        if isinstance(confirmed, dict) and confirmed:
            topic_lines = []
            for topic_id, payload in list(confirmed.items())[:8]:
                if not isinstance(payload, dict):
                    continue
                topic_name = payload.get("topic_name") or topic_id
                summary = (payload.get("summary") or "").strip()
                if not summary:
                    continue
                topic_lines.append(f"- {topic_name}: {summary[:280]}")
            if topic_lines:
                sections.append("Confirmed topics:\n" + "\n".join(topic_lines))

        session_summaries = knowledge_profile.get("session_summaries", [])
        if isinstance(session_summaries, list) and session_summaries:
            latest = session_summaries[-1]
            if isinstance(latest, dict) and latest.get("summary"):
                sections.append(f"Latest merged interview summary: {latest['summary'][:600]}")

        demo_strategy = knowledge_profile.get("demo_strategy", {})
        if isinstance(demo_strategy, dict):
            demo_lines = []
            if demo_strategy.get("demo_flow_summary"):
                demo_lines.append(f"- Demo flow: {demo_strategy['demo_flow_summary'][:280]}")
            if demo_strategy.get("product_capabilities"):
                demo_lines.append(
                    "- Key capabilities shown: "
                    + ", ".join(str(item) for item in demo_strategy["product_capabilities"][:6])
                )
            if demo_strategy.get("key_topics"):
                demo_lines.append(
                    "- Demo topics: "
                    + ", ".join(str(item) for item in demo_strategy["key_topics"][:6])
                )
            if demo_lines:
                sections.append("Demo strategy:\n" + "\n".join(demo_lines))

        return "\n\n".join(sections)

    def _build_facets_context(self, interviewer) -> str:
        """Build context string from raw facets (fallback for interviewers without synthesis)."""
        facets = interviewer.facets or {}
        extracted = interviewer.extracted_content or {}
        product = facets.get("product", {})

        context_parts = []
        if product.get("name"):
            context_parts.append(f"Company/Product: {product['name']}")
        if product.get("description"):
            context_parts.append(f"What they do: {product['description'][:300]}")
        if facets.get("target_audience", {}).get("description"):
            context_parts.append(f"Target audience: {facets['target_audience']['description'][:200]}")

        # Features with source attribution
        features = facets.get("features", [])
        if features:
            for f in features[:8]:
                if isinstance(f, dict):
                    src = f" (from {f['source']})" if f.get("source") else ""
                    desc = f.get("description", "")
                    context_parts.append(f"Feature: {f.get('name', '?')}{src} — {desc[:100]}")

        # Value propositions
        value_props = facets.get("value_propositions", [])
        if value_props:
            for vp in value_props[:3]:
                if isinstance(vp, dict):
                    src = f" (from {vp['source']})" if vp.get("source") else ""
                    context_parts.append(f"Value prop{src}: {vp.get('statement', str(vp))[:150]}")

        # Use cases
        use_cases = facets.get("use_cases", [])
        if use_cases:
            for uc in use_cases[:3]:
                if isinstance(uc, dict):
                    src = f" (from {uc['source']})" if uc.get("source") else ""
                    context_parts.append(f"Use case{src}: {uc.get('scenario', str(uc))[:150]}")

        # Messaging and positioning
        messaging = facets.get("messaging", {})
        if messaging.get("positioning"):
            context_parts.append(f"Positioning: {messaging['positioning'][:200]}")
        if isinstance(messaging.get("differentiators"), list) and messaging["differentiators"]:
            diffs = [str(d) for d in messaging["differentiators"][:3]]
            context_parts.append(f"Differentiators: {', '.join(diffs)}")

        # Pricing
        pricing = facets.get("pricing", {})
        if pricing.get("model") and pricing["model"] != "not mentioned":
            pricing_info = f"Pricing model: {pricing['model']}"
            if pricing.get("tiers_mentioned"):
                pricing_info += f" — tiers: {', '.join(str(t) for t in pricing['tiers_mentioned'][:5])}"
            if pricing.get("pricing_info"):
                pricing_info += f" — {pricing['pricing_info'][:200]}"
            context_parts.append(pricing_info)

        # Objections
        objections = facets.get("objections", [])
        if objections:
            for obj in objections[:5]:
                if isinstance(obj, dict):
                    src = f" (from {obj['source']})" if obj.get("source") else ""
                    context_parts.append(f"Objection{src}: {obj.get('objection', '?')} → {obj.get('response', '')[:150]}")

        # Integrations
        integrations = facets.get("integrations", [])
        if integrations:
            context_parts.append(f"Integrations: {', '.join(str(i) for i in integrations[:10])}")

        # Additional context (from videos)
        additional = facets.get("additional_context", {})
        if additional.get("company_background"):
            context_parts.append(f"Company background: {additional['company_background'][:300]}")
        if additional.get("demo_flow"):
            context_parts.append(f"Demo flow: {additional['demo_flow'][:300]}")
        if isinstance(additional.get("social_proof"), list) and additional["social_proof"]:
            context_parts.append(f"Social proof: {', '.join(str(s) for s in additional['social_proof'][:5])}")

        result = ""
        if context_parts:
            # Build source label from extracted content keys
            sources = []
            if "website" in extracted:
                sources.append("website")
            if "knowledge_base" in extracted:
                sources.append("knowledge base")
            pdf_keys = [k for k in extracted if k.startswith("pdf_") and not k.endswith("_error")]
            video_keys = [k for k in extracted if k.startswith("video_") and not k.endswith("_error")]
            if pdf_keys:
                sources.append(f"{len(pdf_keys)} PDF(s)")
            if video_keys:
                sources.append(f"{len(video_keys)} video(s)")
            source_label = ", ".join(sources) if sources else "their website"

            result += f"\n\nCONTEXT ABOUT THE INTERVIEWEE'S BUSINESS (from {source_label}):\n"
            result += "\n".join(f"- {p}" for p in context_parts)
            result += "\n\nUse this context to ask more informed, specific questions. Reference their actual features and use cases when relevant."

        # Add document summaries from extracted content
        doc_summaries = []
        for key in sorted(extracted.keys()):
            if key.endswith("_error"):
                continue
            content = extracted[key]
            if not isinstance(content, dict):
                continue
            summary = content.get("summary") or content.get("text", "")
            if not summary:
                continue
            if key == "website":
                label = f"Website ({content.get('url', '')})"
            elif key == "knowledge_base":
                label = f"Knowledge Base ({content.get('url', '')})"
            elif key.startswith("pdf_"):
                label = f"PDF: {content.get('filename', key)}"
            elif key.startswith("video_"):
                label = f"Video: {content.get('filename', key)}"
            else:
                label = key
            doc_summaries.append(f"{label}:\n{summary[:2000]}")

        if doc_summaries:
            result += "\n\nDOCUMENT SUMMARIES:\n"
            result += "\n\n".join(doc_summaries)

        return result

    def _extract_json_from_response(self, response_text: str) -> Optional[Dict[str, Any]]:
        """
        Extract JSON from LLM response, handling markdown code blocks.

        Args:
            response_text: Raw response text from Claude

        Returns:
            Parsed JSON dictionary or None if parsing fails
        """
        text = response_text.strip()

        # Try direct parsing first (in case response is clean JSON)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # Handle ```json ... ``` blocks
        if "```json" in text:
            try:
                start = text.find("```json") + 7
                end = text.find("```", start)
                if end > start:
                    json_str = text[start:end].strip()
                    return json.loads(json_str)
            except (json.JSONDecodeError, ValueError):
                pass

        # Handle ``` ... ``` blocks (without json specifier)
        if "```" in text:
            try:
                start = text.find("```") + 3
                # Skip language identifier if present on same line
                newline_pos = text.find("\n", start)
                if newline_pos > start and newline_pos - start < 20:
                    start = newline_pos + 1
                end = text.find("```", start)
                if end > start:
                    json_str = text[start:end].strip()
                    return json.loads(json_str)
            except (json.JSONDecodeError, ValueError):
                pass

        # Try to find JSON object boundaries { ... }
        try:
            start = text.find("{")
            end = text.rfind("}") + 1
            if start >= 0 and end > start:
                json_str = text[start:end]
                return json.loads(json_str)
        except (json.JSONDecodeError, ValueError):
            pass

        return None

    async def get_interview_progress(
        self,
        session_id: UUID
    ) -> Dict[str, Any]:
        """Get current interview progress and state."""
        session = await self.repository.get_session_by_id(session_id)
        if not session:
            raise ValueError(f"Session {session_id} not found")

        rubric = session.interview_rubric or {}
        topics = rubric.get("topics", [])
        current_index = session.current_topic_index or 0
        confidence = session.field_confidence or {}

        overall = self.compute_overall_confidence(rubric, confidence)

        current_topic_name = None
        if current_index < len(topics):
            current_topic_name = topics[current_index]["name"]

        return {
            "session_id": session_id,
            "current_topic_index": current_index,
            "total_topics": len(topics),
            "current_topic_name": current_topic_name,
            "field_confidence": confidence,
            "overall_confidence": overall,
            "is_complete": current_index >= len(topics) or overall >= OVERALL_CONFIDENCE_THRESHOLD
        }
