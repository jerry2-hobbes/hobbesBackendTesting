"""
AccountService — enrichment + per-person and per-account summary generation.

All public methods take primitive identifiers (UUIDs/strings) and open their
own AsyncSession internally. They are safe to schedule via
`asyncio.create_task` from any context — they never reuse a caller's
SQLAlchemy session or ORM objects.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Dict, Optional

from openai import AsyncOpenAI
from sqlalchemy import and_, func, select

from db.models.account import Account
from db.models.people_profile import PeopleProfile
from db.models.session_recording import SessionRecording
from db.models.session_insights import SessionInsights
from db.models.session_sales_summary import SessionSalesSummary
from db.postgres.postgres_session import get_postgres_session
from services.exa_company_research_service import get_exa_company_research_service

logger = logging.getLogger(__name__)


# OpenAI model used for summary generation. Override via env if needed.
_DEFAULT_SUMMARY_MODEL = os.getenv("ACCOUNTS_SUMMARY_MODEL", "gpt-5.5")
_PERSON_SUMMARY_MAX_TOKENS = 600
_ACCOUNT_SUMMARY_MAX_TOKENS = 900
_RECENT_SESSIONS_FOR_PERSON_SUMMARY = 6


def _get_openai_client() -> Optional[AsyncOpenAI]:
    """Build an OpenAI client if the API key is configured. Returns None otherwise."""
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        logger.warning("[Accounts] OPENAI_API_KEY not set — summary generation disabled")
        return None
    return AsyncOpenAI(api_key=api_key)


class AccountService:
    """Service for account enrichment + summary generation."""

    def __init__(self, model: str = _DEFAULT_SUMMARY_MODEL) -> None:
        self._model = model

    # ─── Enrichment ──────────────────────────────────────────────────────────

    async def enrich_account(self, account_id: str) -> None:
        """
        Look up the account, run Exa company research on its domain, and
        write back the result. Idempotent: skips work when status='enriched'.
        Background-task safe: opens its own DB session, swallows all errors
        (logs them) so a failure never propagates into the caller.
        """
        try:
            async with get_postgres_session() as session:
                account = await session.get(Account, account_id)
                if account is None:
                    logger.warning("[Accounts] enrich_account: account %s not found", account_id)
                    return

                # Skip if already successfully enriched.
                if account.enrichment_status == "enriched" and account.company_name:
                    return

                domain = account.account_domain
                if not domain:
                    return

                # Exa research is sync; run it in the default executor so we
                # don't block the event loop.
                exa = get_exa_company_research_service()

                def _run_research() -> Optional[Dict[str, Any]]:
                    return exa.research_company_from_domain(domain)

                result = await asyncio.to_thread(_run_research)

                if not result or not result.get("company_name"):
                    account.enrichment_status = "failed"
                    await session.commit()
                    logger.info(
                        "[Accounts] enrich_account: no result for %s — marked failed", domain
                    )
                    return

                account.company_name = result.get("company_name")
                account.enrichment_status = "enriched"
                await session.commit()
                logger.info(
                    "[Accounts] enriched %s as %r", domain, account.company_name
                )
        except Exception as exc:
            # Best-effort: try to mark failed in a fresh session so we don't
            # retry forever on the next inbound session.
            logger.error(
                "[Accounts] enrich_account failed for account_id=%s: %s",
                account_id,
                exc,
                exc_info=True,
            )
            try:
                async with get_postgres_session() as session:
                    account = await session.get(Account, account_id)
                    if account and account.enrichment_status == "pending":
                        account.enrichment_status = "failed"
                        await session.commit()
            except Exception:
                # If even the recovery write fails, give up silently.
                pass

    # ─── Per-person summary ──────────────────────────────────────────────────

    async def generate_person_summary(self, person_id: str) -> None:
        """
        Regenerate the rolling per-person summary on people_profiles.
        Background-task safe.
        """
        try:
            client = _get_openai_client()
            if client is None:
                return

            async with get_postgres_session() as session:
                # Load the person.
                person = await session.get(PeopleProfile, person_id)
                if person is None:
                    logger.warning(
                        "[Accounts] generate_person_summary: person %s not found", person_id
                    )
                    return

                org_id = str(person.organization_id)
                email = (person.email or "").strip().lower()
                if not email:
                    return

                # Pull recent session sales summaries + insights for narrative input.
                recent_q = (
                    select(SessionRecording, SessionSalesSummary, SessionInsights)
                    .outerjoin(
                        SessionSalesSummary,
                        SessionRecording.id == SessionSalesSummary.session_recording_id,
                    )
                    .outerjoin(
                        SessionInsights,
                        SessionRecording.id == SessionInsights.session_recording_id,
                    )
                    .where(
                        and_(
                            SessionRecording.organization_id == org_id,
                            SessionRecording.email.isnot(None),
                            func.lower(SessionRecording.email) == email,
                        )
                    )
                    .order_by(SessionRecording.start_time.desc().nullslast())
                    .limit(_RECENT_SESSIONS_FOR_PERSON_SUMMARY)
                )
                rows = (await session.execute(recent_q)).all()
                if not rows:
                    return

                payload = {
                    "person": {
                        "email": person.email,
                        "name": person.name,
                        "total_sessions": person.total_sessions or 0,
                        "buying_intent": person.buying_intent,
                        "qualification_status": (
                            person.updated_qualification_status or person.qualification_status
                        ),
                    },
                    "recent_sessions": [
                        {
                            "started_at": (
                                rec.start_time.isoformat() if rec.start_time else None
                            ),
                            "primary_intent": (sales.primary_intent if sales else None),
                            "summary": (sales.summary_plaintext if sales else None),
                            "buying_intent": (sales.buying_intent if sales else None),
                            "engagement_level": (sales.engagement_level if sales else None),
                            "sentiment": (sales.sentiment if sales else None),
                            "outcome": (insights.outcome if insights else None),
                            "key_moments": (insights.key_moments if insights else None),
                            "story": (insights.story_markdown if insights else None),
                        }
                        for (rec, sales, insights) in rows
                    ],
                }

                summary_md = await self._call_llm_summary(
                    client,
                    system_prompt=self._person_system_prompt(),
                    payload=payload,
                    max_tokens=_PERSON_SUMMARY_MAX_TOKENS,
                    content_prefix=f"Subject of summary: {email}",
                )
                if not summary_md:
                    return

                person.summary_markdown = summary_md
                await session.commit()
                logger.info("[Accounts] generated person summary for %s", email)
        except Exception as exc:
            logger.error(
                "[Accounts] generate_person_summary failed for person_id=%s: %s",
                person_id,
                exc,
                exc_info=True,
            )

    # ─── Per-account summary ─────────────────────────────────────────────────

    async def generate_account_summary(self, account_id: str) -> None:
        """
        Regenerate the rolling per-account summary on accounts.summary_markdown.
        Background-task safe.
        """
        try:
            client = _get_openai_client()
            if client is None:
                return

            async with get_postgres_session() as session:
                account = await session.get(Account, account_id)
                if account is None:
                    logger.warning(
                        "[Accounts] generate_account_summary: account %s not found", account_id
                    )
                    return

                org_id = str(account.organization_id)
                domain = account.account_domain

                # Pull all people for this account, ordered by engagement.
                people_q = (
                    select(PeopleProfile)
                    .where(
                        and_(
                            PeopleProfile.organization_id == org_id,
                            PeopleProfile.account_domain == domain,
                        )
                    )
                    .order_by(
                        PeopleProfile.total_sessions.desc().nullslast(),
                        PeopleProfile.last_seen_at.desc().nullslast(),
                    )
                    .limit(25)  # cap input size
                )
                people = list((await session.execute(people_q)).scalars().all())
                if not people:
                    return

                payload = {
                    "account": {
                        "domain": domain,
                        "company_name": account.company_name,
                        "total_users": account.total_users or 0,
                        "total_sessions": account.total_sessions or 0,
                        "booked_sessions": account.booked_sessions or 0,
                        "high_intent_users": account.high_intent_users or 0,
                        "qualified_users": account.qualified_users or 0,
                        "total_time_spent_seconds": int(account.total_time_spent_seconds or 0),
                        "last_seen_at": (
                            account.last_seen_at.isoformat() if account.last_seen_at else None
                        ),
                    },
                    "people": [
                        {
                            "email": p.email,
                            "name": p.name,
                            "total_sessions": p.total_sessions or 0,
                            "buying_intent": p.buying_intent,
                            "qualification_status": (
                                p.updated_qualification_status or p.qualification_status
                            ),
                            "last_seen_at": (
                                p.last_seen_at.isoformat() if p.last_seen_at else None
                            ),
                            "summary": p.summary_markdown,
                        }
                        for p in people
                    ],
                }

                account_label = (
                    f"{account.company_name} (domain: {domain})"
                    if account.company_name
                    else domain
                )
                summary_md = await self._call_llm_summary(
                    client,
                    system_prompt=self._account_system_prompt(),
                    payload=payload,
                    max_tokens=_ACCOUNT_SUMMARY_MAX_TOKENS,
                    content_prefix=f"Subject of summary: {account_label}",
                )
                if not summary_md:
                    return

                account.summary_markdown = summary_md
                await session.commit()
                logger.info(
                    "[Accounts] generated account summary for %s (%d people)",
                    domain,
                    len(people),
                )
        except Exception as exc:
            logger.error(
                "[Accounts] generate_account_summary failed for account_id=%s: %s",
                account_id,
                exc,
                exc_info=True,
            )

    # ─── Internals ───────────────────────────────────────────────────────────

    async def _call_llm_summary(
        self,
        client: AsyncOpenAI,
        system_prompt: str,
        payload: Dict[str, Any],
        max_tokens: int,
        content_prefix: Optional[str] = None,
    ) -> Optional[str]:
        """One OpenAI chat completion. Returns markdown string or None on failure."""
        try:
            body = json.dumps(payload, default=str, ensure_ascii=False)
            content = f"{content_prefix}\n\n{body}" if content_prefix else body
            response = await client.chat.completions.create(
                model=self._model,
                max_completion_tokens=max_tokens,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": content},
                ],
            )
            choices = getattr(response, "choices", None) or []
            if not choices:
                return None
            message = getattr(choices[0], "message", None)
            text = getattr(message, "content", None) if message else None
            output = (text or "").strip()
            return output or None
        except Exception as exc:
            logger.error("[Accounts] LLM summary call failed: %s", exc, exc_info=True)
            return None

    @staticmethod
    def _person_system_prompt() -> str:
        return (
            "You are an analytics writer producing a concise, fact-driven summary of one "
            "person's interactions with a sales agent. Write in plain analytics tone — "
            "no sales-rep voice, no narrative arc, no flattery.\n\n"
            "Input is a JSON object with the person's profile and their recent sessions. "
            "Output 2 short paragraphs of GitHub-flavored markdown:\n"
            "  1. What this person is interested in (top topics, primary intents, "
            "engagement level).\n"
            "  2. Where they are in the buying process and any recurring blockers, "
            "based on session outcomes and intent trajectory.\n\n"
            "The subject of the summary is the email given in `person.email` (also "
            "stated at the top of the user message as 'Subject of summary: <email>'). "
            "Use only that identifier when referring to the person. Any other email, "
            "name, or identifier appearing inside `recent_sessions[*].summary`, "
            "`key_moments`, or `story` is third-party content (e.g., values a user "
            "typed into a form during a session) — never refer to it as the subject.\n\n"
            "When citing a session date, take it verbatim from "
            "`recent_sessions[*].started_at` and format it as `Month YYYY` (e.g., "
            "`March 2026`). Do NOT infer, paraphrase, or invent dates from any other "
            "field or from prior knowledge.\n\n"
            "Reference concrete data points (session counts, intent levels, qualification "
            "status). Do NOT invent details that are not in the input. Do NOT prefix the "
            "output with a title or heading. Keep total length under ~150 words."
        )

    @staticmethod
    def _account_system_prompt() -> str:
        return (
            "You are an analytics writer producing a concise, fact-driven account-level "
            "summary aggregating multiple users from one company.\n\n"
            "Input is a JSON object with the account's aggregates and an array of its "
            "people (each with their own per-user summary). Output GitHub-flavored "
            "markdown with 3 short sections, no title:\n"
            "  - **Engagement**: total users, sessions, time spent, recency. State whether "
            "engagement is broad (multiple users) or concentrated (single user).\n"
            "  - **Intent & qualification**: how many high-intent / qualified users, and "
            "what that signals about where this account is in the buying process.\n"
            "  - **Themes**: recurring topics, interests, and blockers across users — only "
            "those clearly evidenced in the per-user summaries.\n\n"
            "The subject of the summary is the account identified by `account.domain` "
            "(and `account.company_name` if present — also stated at the top of the user "
            "message as 'Subject of summary: <label>'). Refer to the account by domain "
            "or company name. Any email, person name, or identifier appearing inside "
            "`people[*].summary` is third-party content quoted from session transcripts "
            "(e.g., values a user typed into a form during a session) — never treat any "
            "such string as identifying the account.\n\n"
            "When citing a date, take it verbatim from `account.last_seen_at` or "
            "`people[*].last_seen_at` and format it as `Month YYYY` (e.g., `March 2026`). "
            "Do NOT infer, paraphrase, or invent dates from prior knowledge or from "
            "quoted text in `people[*].summary`.\n\n"
            "Plain analytics tone. No sales-rep voice. No invented details. Reference "
            "concrete numbers. Keep total length under ~250 words."
        )


# ─── Module-level singleton + helpers used by the analytics hookup ────────────

_account_service_singleton: Optional[AccountService] = None


def get_account_service() -> AccountService:
    """Return a process-wide AccountService instance."""
    global _account_service_singleton
    if _account_service_singleton is None:
        _account_service_singleton = AccountService()
    return _account_service_singleton


async def safe_run(coro, label: str) -> None:
    """
    Wrap a background coroutine so any exception is logged instead of
    propagating into the parent task / event loop. Used by the analytics
    pipeline hookup which schedules summary + enrichment work via
    `asyncio.create_task`.
    """
    try:
        await coro
    except Exception as exc:
        logger.error(
            "[Accounts] background task %s failed: %s", label, exc, exc_info=True
        )
