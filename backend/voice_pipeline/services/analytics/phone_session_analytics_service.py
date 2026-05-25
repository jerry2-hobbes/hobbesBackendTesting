"""
Phone session analytics service - Generate AI-powered insights for phone calls.
"""

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from google import genai
from google.genai import types
from loguru import logger
from services.langfuse_service import (
    trace_generation,
    sync_session_summary_classification_to_langfuse,
)

from db.postgres.postgres_session import get_postgres_session
from voice_pipeline.services.analytics.phone_analytics_schema import PhoneSessionAnalytics
from db.repositories.session_recording_repository import SessionRecordingRepository
from db.repositories.session_transcript_repository import SessionTranscriptRepository
from db.repositories.session_insights_repository import SessionInsightsRepository
from db.repositories.session_sales_summary_repository import SessionSalesSummaryRepository
from db.repositories.session_conversation_timeline_repository import SessionConversationTimelineRepository
from db.repositories.session_topics_repository import SessionTopicsRepository
from db.repositories.session_objections_repository import SessionObjectionsRepository
from db.repositories.session_diagnostics_repository import SessionDiagnosticsRepository
from db.repositories.people_profile_repository import PeopleProfileRepository
from voice_pipeline.services.analytics.email_service import EmailService
from voice_pipeline.services.sales_agent_service import get_sales_agent_for_org
from slack.services.slack_notification_service import notify_if_configured as notify_slack
from webhooks.service import send_webhooks_if_configured as send_webhooks

# Accounts feature: imported at module load time so the hookup paths don't
# pay an inline-import cost on every session.
from accounts.utils import extract_account_domain
from accounts.services.account_service import get_account_service, safe_run
from db.repositories.account_repository import AccountRepository


class PhoneSessionAnalyticsService:
    """
    Generate session insights for phone calls using Gemini AI.

    Uses Gemini 3.1 Pro Preview for advanced reasoning and structured output
    capabilities needed for comprehensive sales analytics.
    """

    def __init__(self, api_key: Optional[str] = None, model: str = "gemini-3.1-pro-preview"):
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        self.model = model

        if not self.api_key:
            logger.warning("Gemini API key not configured for phone session analytics")
            self.client = None
        else:
            try:
                self.client = genai.Client(api_key=self.api_key)
            except Exception as e:
                logger.error(f"Failed to initialize Gemini client for analytics: {e}")
                self.client = None

        # Accounts feature: account-related background work is collected during
        # `_save_insights` (which runs inside the analytics transaction) and
        # only scheduled AFTER the parent commit succeeds. This prevents a
        # race where the background task opens a fresh DB session and queries
        # the accounts/people rows before the parent transaction is durable.
        # Each call to generate_session_insights instantiates a fresh service
        # (see pipecat_voice_agent.py), so this list is per-call state.
        self._pending_account_tasks: List[Dict[str, Any]] = []

    async def generate_session_insights(self, session_recording_id: UUID) -> Optional[Dict[str, Any]]:
        """
        Generate AI-powered insights for a completed phone session.

        Args:
            session_recording_id: UUID of the session recording

        Returns:
            Dictionary with session insights or None if generation fails
        """
        if not self.client:
            logger.warning(f"Cannot generate insights for session {session_recording_id} - no Gemini client")
            return None

        try:
            async with get_postgres_session() as db_session:
                # Get session recording
                recording_repo = SessionRecordingRepository(db_session)
                recording = await recording_repo.get_by_session_id(str(session_recording_id))

                if not recording:
                    logger.error(f"Session recording {session_recording_id} not found")
                    return None

                # Get transcript entries
                transcript_repo = SessionTranscriptRepository(db_session)
                transcript_entries = await transcript_repo.get_by_session_id_ordered(str(session_recording_id))

                if not transcript_entries:
                    logger.warning(f"No transcript entries found for session {session_recording_id}")
                    return None

                # Build conversation transcript
                conversation = []
                for entry in transcript_entries:
                    speaker_label = "Customer" if entry.speaker == "user" else "Agent"
                    conversation.append(f"{speaker_label}: {entry.text}")

                full_transcript = "\n".join(conversation)

                # Calculate duration
                duration_seconds = 0
                if recording.start_time and recording.end_time:
                    duration_seconds = (recording.end_time - recording.start_time).total_seconds()

                # Calculate conversation turns
                num_turns = len(transcript_entries)

                # Build prompt for Gemini
                # Pass send_recap_email to skip email generation if user didn't opt in
                prompt = self._build_analysis_prompt(
                    full_transcript,
                    duration_seconds,
                    num_turns,
                    send_recap_email=recording.send_recap_email
                )

                # Call Gemini API with structured output
                logger.info(f"Generating insights for phone session {session_recording_id}")

                # Configure structured output with Pydantic schema
                response_config = types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=PhoneSessionAnalytics
                )

                timeout_seconds = float(os.environ.get("PHONE_SESSION_ANALYTICS_TIMEOUT_SECONDS", "90"))
                try:
                    result = await asyncio.wait_for(
                        self.client.aio.models.generate_content(
                            model=self.model,
                            contents=prompt,
                            config=response_config,
                        ),
                        timeout=timeout_seconds,
                    )
                except asyncio.TimeoutError:
                    logger.error(
                        "Gemini analytics generation timed out after {}s for phone session {}",
                        timeout_seconds,
                        session_recording_id,
                    )
                    return None

                if not result or not result.text:
                    logger.error("No response from Gemini")
                    return None

                # Parse the structured response directly into our Pydantic model
                try:
                    analytics_model = PhoneSessionAnalytics.model_validate_json(result.text)
                    insights = analytics_model.model_dump()

                    # Extract token usage from Gemini response
                    usage = None
                    if hasattr(result, 'usage_metadata') and result.usage_metadata:
                        usage = {
                            "input_tokens": getattr(result.usage_metadata, 'prompt_token_count', None),
                            "output_tokens": getattr(result.usage_metadata, 'candidates_token_count', None),
                            "total_tokens": getattr(result.usage_metadata, 'total_token_count', None),
                        }

                    # Trace to Langfuse
                    sales_summary = insights.get('sales_summary', {})
                    trace_generation(
                        name="session-analytics",
                        model=self.model,
                        input={
                            "session_id": str(session_recording_id),
                            "duration_seconds": duration_seconds,
                            "num_turns": num_turns,
                            "transcript_preview": full_transcript[:500],
                        },
                        output={
                            "qualification_status": sales_summary.get('qualification_status'),
                            "buying_intent": sales_summary.get('buying_intent'),
                            "qualification_stage": sales_summary.get('qualification_stage'),
                            "engagement_level": sales_summary.get('engagement_level'),
                        },
                        usage=usage,
                        session_id=str(session_recording_id),
                        metadata={
                            "duration_seconds": duration_seconds,
                            "num_turns": num_turns,
                            "send_recap_email": recording.send_recap_email,
                        },
                    )

                except Exception as e:
                    logger.error(f"Failed to parse structured output: {e}")
                    logger.debug(f"Response text: {result.text[:500]}")
                    # Trace failure
                    trace_generation(
                        name="session-analytics",
                        model=self.model,
                        input={"session_id": str(session_recording_id)},
                        output={"error": str(e)},
                        session_id=str(session_recording_id),
                        level="ERROR",
                    )
                    return None

                # Save insights to database
                if insights:
                    await self._save_insights(db_session, session_recording_id, insights)
                    await db_session.commit()

                    # Accounts feature: schedule deferred background work now
                    # that the parent transaction has committed and the new
                    # accounts/people rows are visible to fresh DB sessions.
                    # Best-effort — must not block recap email delivery below.
                    try:
                        self._schedule_pending_account_tasks()
                    except Exception:
                        logger.error(
                            "Failed to schedule account background tasks for session %s",
                            session_recording_id,
                            exc_info=True,
                        )

                    # Log sales-specific metrics for visibility
                    sales_summary = insights.get('sales_summary', {})
                    logger.info(
                        f"✓ Generated sales insights for session {session_recording_id}: "
                        f"qualification_status={sales_summary.get('qualification_status')}, "
                        f"intent={sales_summary.get('buying_intent')}, "
                        f"stage={sales_summary.get('qualification_stage')}, "
                        f"engagement={sales_summary.get('engagement_level')}"
                    )

                    # Send email summary if all conditions are met:
                    # 1. Conversation is substantial (duration >= 60s AND turns >= 4)
                    # 2. Agent has recap_email configured
                    # 3. User has opted in (send_recap_email=true)
                    # 4. User provided email address
                    # 5. AI generated email summary

                    # Check if conversation is substantial enough for email recap
                    is_substantial = duration_seconds >= 60 and num_turns >= 4

                    if (
                        is_substantial
                        and recording.send_recap_email
                        and recording.email
                        and sales_summary.get('email_summary')
                    ):
                        # Get sales agent to check if recap email is configured
                        sales_agent = await get_sales_agent_for_org(str(recording.organization_id))

                        if sales_agent and sales_agent.recap_email:
                            email_summary_text = sales_summary.get('email_summary')
                            email_sent = await self._send_email_summary(
                                to_email=recording.email,
                                email_summary=email_summary_text,
                                session_recording_id=session_recording_id,
                                from_email=sales_agent.recap_email,
                                calendar_link=sales_agent.calendar_link,
                                contact_email=sales_agent.contact_email
                            )

                            # Save the email content to the session recording if it was sent successfully
                            if email_sent:
                                try:
                                    await self._save_recap_email_content(
                                        db_session=db_session,
                                        session_recording_id=session_recording_id,
                                        email_content=email_summary_text
                                    )
                                    # Commit the recap email content save
                                    await db_session.commit()
                                    logger.info(f"✓ Committed recap email content to DB for session {session_recording_id}")
                                except Exception as e:
                                    logger.error(f"Failed to save recap email content for session {session_recording_id}: {e}")
                                    await db_session.rollback()
                        else:
                            logger.debug(
                                f"Skipping recap email for session {session_recording_id} - "
                                f"agent has no recap_email configured"
                            )
                    elif not is_substantial:
                        logger.debug(
                            f"Skipping recap email for session {session_recording_id} - "
                            f"conversation too short (duration={duration_seconds:.1f}s, turns={num_turns})"
                        )
                    elif not recording.send_recap_email:
                        logger.debug(
                            f"Skipping recap email for session {session_recording_id} - "
                            f"user did not opt in (send_recap_email=false)"
                        )

                    return insights

        except Exception as e:
            # Suppress connection closed errors during shutdown - these are expected
            error_msg = str(e).lower()
            if "connection is closed" in error_msg or "connection was closed" in error_msg:
                logger.debug(
                    f"Analytics generation for {session_recording_id} interrupted by shutdown "
                    "(database connection closed) - this is normal during shutdown"
                )
            else:
                logger.error(f"Failed to generate session insights for {session_recording_id}: {e}")

        return None

    def _build_analysis_prompt(self, transcript: str, duration_seconds: float, num_turns: int, send_recap_email: bool = False) -> str:
        """Build the analysis prompt for Gemini."""
        duration_minutes = duration_seconds / 60

        # Determine if conversation is substantial enough for email recap
        # Minimum thresholds: 60 seconds (1 minute) AND 4 turns (2 back-and-forth exchanges)
        is_substantial_conversation = duration_seconds >= 60 and num_turns >= 4

        # Build email_summary instruction based on conversation length AND user opt-in
        # Only generate email content if user opted in AND conversation is substantial
        if send_recap_email and is_substantial_conversation:
            email_summary_instruction = '''ONLY generate this if the conversation is substantial (duration >= 60 seconds AND turns >= 4). Otherwise set to null. If generating: Start with a brief, warm greeting that references their context (e.g., 'Great chatting with you about [their use case/role]!' or 'Thanks for exploring how we can help with [their goal]!'). Then use a concise, structured recap with bullet points.

REQUIRED FORMAT - You MUST use exactly this structure:

**What we covered:**
• [Feature/topic 1 they explored]
• [Feature/topic 2 they explored]
• [Any specific questions they asked]

**Key takeaways:**
• [Main benefit or insight relevant to their use case]
• [Another relevant point if applicable]

IMPORTANT: Keep the section headers exactly as shown (**What we covered:** and **Key takeaways:**). Within the bullet points, use plain text without any formatting symbols - do NOT use *asterisks* or **double asterisks** for emphasis within the bullet text. Use 'we' language. DO NOT include sign-offs or contact details - the email template handles that.'''
        else:
            # Don't generate email content if user didn't opt in OR conversation too short
            if not send_recap_email:
                email_summary_instruction = "null - user did not opt in for recap email"
            else:
                email_summary_instruction = "null - conversation too short for email recap"

        return f"""You are a sales conversation analytics expert for an AI-powered product demo platform. Analyze this sales call between a prospect and an AI sales agent (Hobbes) demonstrating the Hobbes platform.

**Call Details:**
- Duration: {duration_seconds:.1f} seconds ({duration_minutes:.1f} minutes)
- Conversation turns: {num_turns}
- User opted in for recap email: {"Yes" if send_recap_email else "No"}
- Substantial conversation: {"Yes" if is_substantial_conversation else "No (too short for email recap)"}
- Agent: AI-powered sales assistant with video demonstrations and interactive product tours

**Conversation Transcript:**
{transcript}

**Email Summary Instruction:**
{email_summary_instruction}

**Analysis Guidelines:**

1. **Sales Summary:**
   - Primary intent: Single sentence capturing why they called
   - Qualification status: qualified (good fit, interested), unqualified (not a fit), unknown (needs time/insufficient info)
   - Qualification reason: brief explanation of why this qualification status was chosen
   - Do NOT classify booking; booking is derived separately from transcript markers
   - Qualification stage: lead → mql (marketing qualified) → sql (sales qualified) → opportunity
   - Buying intent: Based on pricing questions, timeline urgency, decision authority
   - Engagement: How actively they participated

2. **Conversation Timeline:**
   - Break call into 3-7 key moments
   - Use milestone types: introduction, discovery (asking questions), demo (showing features), objection (concern raised), pricing (cost discussion), close (next steps)
   - Include timestamp_offset_s relative to call start
   - Note which features were mentioned at each stage

3. **Topics:**
   - Identify 2-5 main topics discussed
   - Rate interest level by questions asked and time spent
   - Outcome: needs_shown (not demoed yet), shown (was demonstrated), resolved (satisfied), blocker (dealbreaker)

4. **Objections:**
   - List any concerns, questions, or blockers
   - Severity: blocker (must resolve), concern (needs addressing), question (informational)
   - Note if the agent successfully handled it

5. **Qualification (BANT/MEDDIC):**
   - Budget: Extract any budget/cost discussions
   - Authority: Is this person a decision maker? What's their role?
   - Need: What pain points did they express?
   - Timeline: When do they need this by?

Focus on extracting actionable sales intelligence to help the sales team follow up effectively.
"""


    def _schedule_pending_account_tasks(self) -> None:
        """
        Schedule queued account-related background work.

        Must be called AFTER the analytics pipeline's db_session.commit()
        succeeds — at that point the upserted account/people rows are durable
        and visible to the fresh sessions that the background tasks will open.
        Calling this before commit would race the new rows being written.

        Each call drains the queue, so subsequent calls within the same
        analytics invocation are no-ops.
        """
        if not self._pending_account_tasks:
            return

        pending = self._pending_account_tasks
        self._pending_account_tasks = []
        svc = get_account_service()

        for task in pending:
            account_id = task["account_id"]
            person_id = task["person_id"]
            needs_enrichment = task["needs_enrichment"]
            domain = task["account_domain"]

            try:
                if needs_enrichment:
                    asyncio.create_task(
                        safe_run(svc.enrich_account(account_id), "enrich_account")
                    )
                asyncio.create_task(
                    safe_run(
                        svc.generate_person_summary(person_id),
                        "generate_person_summary",
                    )
                )
                asyncio.create_task(
                    safe_run(
                        svc.generate_account_summary(account_id),
                        "generate_account_summary",
                    )
                )
                logger.info(
                    "✓ Scheduled account hookup for domain={} account_id={}",
                    domain,
                    account_id,
                )
            except Exception as schedule_exc:
                # asyncio.create_task can raise only if no running event loop
                # is available, which shouldn't happen here but is logged
                # defensively so the analytics pipeline never propagates.
                logger.error(
                    "Failed to schedule account background tasks for {}: {}",
                    domain,
                    schedule_exc,
                )

    async def _save_insights(
        self,
        db_session,
        session_recording_id: UUID,
        insights: Dict[str, Any]
    ) -> None:
        """Save parsed insights to the new sales analytics tables."""

        # Get the session recording to access organization_id
        recording_repo = SessionRecordingRepository(db_session)
        recording = await recording_repo.get_by_session_id(str(session_recording_id))

        if not recording or not recording.organization_id:
            logger.error(f"Cannot save insights - session {session_recording_id} not found or missing organization_id")
            return

        organization_id = str(recording.organization_id)

        # 1. Save Sales Summary
        sales_summary_data = insights.get("sales_summary", {})
        saved_sales_summary = None
        if sales_summary_data:
            # Add email from session recording to sales summary
            if recording.email and "email" not in sales_summary_data:
                sales_summary_data["email"] = recording.email

            # Derive booked_status and session_status from persisted transcripts
            transcript_repo = SessionTranscriptRepository(db_session)
            has_booking_marker = await transcript_repo.has_booking_marker(str(session_recording_id))
            user_message_count = await transcript_repo.get_user_message_count(str(session_recording_id))

            sales_summary_data["booked_status"] = "booked" if has_booking_marker else "not_booked"
            sales_summary_data["session_status"] = "active" if user_message_count >= 2 else "inactive"
            sales_summary_data["classification_source"] = "session_summary_v1"
            sales_summary_data["classification_version"] = 1
            sales_summary_data["classified_at"] = datetime.now(timezone.utc)

            sales_summary_repo = SessionSalesSummaryRepository(db_session)
            saved_sales_summary = await sales_summary_repo.create_or_update_sales_summary(
                session_id=str(session_recording_id),
                organization_id=organization_id,
                summary_data=sales_summary_data
            )
            logger.info(f"✓ Saved sales summary for session {session_recording_id}")

            # Best-effort projection of classification markers to Langfuse.
            # We store these as idempotent score markers keyed by trace/session.
            try:
                effective_qualification_status = (
                    saved_sales_summary.updated_qualification_status
                    or saved_sales_summary.qualification_status
                    or "unknown"
                )
                sync_result = sync_session_summary_classification_to_langfuse(
                    session_recording_id=str(session_recording_id),
                    organization_id=organization_id,
                    trace_id=recording.langfuse_trace_id,
                    summary_version=1,
                    qualification_reason=saved_sales_summary.qualification_reason,
                    classification={
                        "qualification_status": saved_sales_summary.qualification_status,
                        "effective_qualification_status": effective_qualification_status,
                        "booked_status": saved_sales_summary.booked_status,
                        "session_status": saved_sales_summary.session_status,
                        "buying_intent": saved_sales_summary.buying_intent,
                        "engagement_level": saved_sales_summary.engagement_level,
                    },
                )
                if sync_result.get("success"):
                    await sales_summary_repo.update_sales_summary(
                        str(session_recording_id),
                        {
                            "langfuse_synced_at": datetime.now(timezone.utc),
                            "langfuse_sync_error": "",
                        },
                    )
                    resolved_trace_id = sync_result.get("trace_id")
                    if resolved_trace_id and not recording.langfuse_trace_id:
                        await recording_repo.update_by_id(
                            session_id=str(session_recording_id),
                            update_data={"langfuse_trace_id": resolved_trace_id},
                        )
                    logger.info(
                        "✓ Synced session summary classification markers to Langfuse (session={}, trace={})",
                        session_recording_id,
                        sync_result.get("trace_id"),
                    )
                else:
                    await sales_summary_repo.update_sales_summary(
                        str(session_recording_id),
                        {"langfuse_sync_error": sync_result.get("error") or "unknown sync error"},
                    )
                    logger.warning(
                        "Failed syncing session summary markers to Langfuse (session={}): {}",
                        session_recording_id,
                        sync_result.get("error"),
                    )
            except Exception as sync_exc:
                logger.warning(
                    "Session summary Langfuse sync failed unexpectedly for session {}: {}",
                    session_recording_id,
                    sync_exc,
                )

        # Upsert People Profile
        try:
            if recording.email:
                normalized_email = recording.email.strip().lower()
                people_repo = PeopleProfileRepository(db_session)

                # Calculate duration
                duration_s = None
                if recording.start_time and recording.end_time:
                    duration_s = int((recording.end_time - recording.start_time).total_seconds())

                # Get source and location from diagnostics
                diag_repo = SessionDiagnosticsRepository(db_session)
                diagnostics = await diag_repo.find_one({"session_recording_id": str(session_recording_id)})
                source = diagnostics.utm_source if diagnostics else None
                location_parts = []
                if diagnostics:
                    if diagnostics.geo_city:
                        location_parts.append(diagnostics.geo_city)
                    if diagnostics.geo_country:
                        location_parts.append(diagnostics.geo_country)
                location = ", ".join(location_parts) if location_parts else None

                # Isolate people-profile writes so failures don't poison the outer transaction.
                async with db_session.begin_nested():
                    person_profile = await people_repo.upsert_after_session(
                        org_id=organization_id,
                        email=normalized_email,
                        session_data={
                            "last_seen_at": recording.start_time or recording.created_at,
                            "duration_seconds": duration_s,
                            "source": source,
                            "location": location,
                            "name": recording.name,
                            "phone": recording.phone,
                            "business": recording.business,
                            "qualification_status": sales_summary_data.get("qualification_status"),
                            "buying_intent": sales_summary_data.get("buying_intent"),
                        }
                    )
                logger.info(f"✓ Upserted people profile for {normalized_email}")

                # Accounts feature: roll this person up to a domain-based
                # account (when their email is corporate, not free-provider).
                # We perform the upsert inline (so its writes share the same
                # outer transaction as the rest of analytics) but DEFER
                # scheduling the background enrichment + summary tasks until
                # after the parent's db_session.commit() returns. The deferred
                # tasks live in self._pending_account_tasks and are drained
                # by _schedule_pending_account_tasks() after commit.
                # Failures here must never block the analytics pipeline.
                try:
                    account_domain = extract_account_domain(normalized_email)
                    if account_domain:
                        account_repo = AccountRepository(db_session)
                        async with db_session.begin_nested():
                            account = await account_repo.upsert_after_session(
                                org_id=organization_id,
                                account_domain=account_domain,
                            )
                        # Capture only primitive IDs and primitive flags —
                        # background tasks must never receive ORM objects.
                        self._pending_account_tasks.append(
                            {
                                "account_id": str(account.id),
                                "person_id": str(person_profile.id),
                                "needs_enrichment": account.enrichment_status == "pending",
                                "account_domain": account_domain,
                            }
                        )
                except Exception as account_exc:
                    # Account-level work is best-effort. Log and move on.
                    logger.error(
                        "Account hookup failed for %s: %s",
                        normalized_email,
                        account_exc,
                        exc_info=True,
                    )
        except Exception as e:
            logger.error(f"Failed to upsert people profile: {e}")

        # 2. Save Conversation Timeline
        timeline_data = insights.get("conversation_timeline", [])
        if timeline_data:
            timeline_repo = SessionConversationTimelineRepository(db_session)

            # Delete existing timeline events first
            await timeline_repo.delete_by_session_id(str(session_recording_id))

            # Create new timeline events
            await timeline_repo.create_multiple_events(
                session_id=str(session_recording_id),
                events_data=timeline_data
            )
            logger.info(f"✓ Saved {len(timeline_data)} timeline events for session {session_recording_id}")

        # 3. Save Topics
        topics_data = insights.get("topics", [])
        if topics_data:
            topics_repo = SessionTopicsRepository(db_session)

            # Delete existing topics first
            await topics_repo.delete_by_session_id(str(session_recording_id))

            # Create new topics
            await topics_repo.create_multiple_topics(
                session_id=str(session_recording_id),
                topics_data=topics_data
            )
            logger.info(f"✓ Saved {len(topics_data)} topics for session {session_recording_id}")

        # 4. Save Objections
        objections_data = insights.get("objections", [])
        if objections_data:
            objections_repo = SessionObjectionsRepository(db_session)

            # Delete existing objections first
            await objections_repo.delete_by_session_id(str(session_recording_id))

            # Create new objections
            await objections_repo.create_multiple_objections(
                session_id=str(session_recording_id),
                objections_data=objections_data
            )
            logger.info(f"✓ Saved {len(objections_data)} objections for session {session_recording_id}")

        # 5. Send Slack notification if configured
        if sales_summary_data:
            try:
                # Get the saved summary for notification
                sales_summary = await sales_summary_repo.get_by_session_id(str(session_recording_id))
                if sales_summary:
                    await notify_slack(
                        organization_id=recording.organization_id,
                        session=recording,
                        summary=sales_summary,
                    )
            except Exception as e:
                # Don't fail the whole process if Slack notification fails
                logger.warning(f"Failed to send Slack notification for session {session_recording_id}: {e}")

            # 6. Send webhook notifications if configured
            try:
                if sales_summary:
                    await send_webhooks(
                        organization_id=recording.organization_id,
                        session=recording,
                        summary=sales_summary,
                    )
            except Exception as e:
                # Don't fail the whole process if webhook delivery fails
                logger.warning(f"Failed to send webhooks for session {session_recording_id}: {e}")

    async def _send_email_summary(
        self,
        to_email: str,
        email_summary: str,
        session_recording_id: UUID,
        from_email: str,
        calendar_link: Optional[str] = None,
        contact_email: Optional[str] = None
    ) -> bool:
        """
        Send email summary to user.

        Args:
            to_email: User's email address
            email_summary: Summary text to send
            session_recording_id: Session ID for tracking
            from_email: Email address to send from (agent's recap_email)
            calendar_link: Optional calendar booking link
            contact_email: Optional contact email for questions

        Returns:
            True if email was sent successfully, False otherwise
        """
        try:
            email_service = EmailService(from_email=from_email)
            success = await email_service.send_session_summary(
                to_email=to_email,
                session_summary=email_summary,
                company_name="Hobbes",
                session_id=str(session_recording_id),
                calendar_link=calendar_link,
                contact_email=contact_email
            )

            if success:
                logger.info(f"✓ Sent summary email to {to_email} from {from_email} for session {session_recording_id}")
            else:
                logger.warning(f"Failed to send summary email to {to_email} for session {session_recording_id}")

            return success

        except Exception as e:
            logger.error(f"Error sending summary email to {to_email}: {e}")
            return False

    async def _save_recap_email_content(
        self,
        db_session,
        session_recording_id: UUID,
        email_content: str
    ) -> None:
        """
        Save the recap email content to the session recording.

        Args:
            db_session: Database session
            session_recording_id: Session ID
            email_content: The email summary content that was sent
        """
        try:
            recording_repo = SessionRecordingRepository(db_session)
            await recording_repo.update_by_id(
                session_id=str(session_recording_id),
                update_data={"recap_email_content": email_content}
            )
            logger.info(f"✓ Saved recap email content for session {session_recording_id} (will commit in caller)")

        except Exception as e:
            logger.error(f"Error saving recap email content for session {session_recording_id}: {e}")
            raise  # Re-raise so caller knows it failed
