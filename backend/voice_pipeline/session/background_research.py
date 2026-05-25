"""Helpers for company research attached to browser voice sessions."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any

from voice_pipeline.core.models import VisitorCompanyContext


def is_essentially_fake_email(email_result: Any) -> bool:
    """Return True for clearly fake emails that should hard-block call startup."""
    return bool(
        email_result.is_disposable
        or not email_result.syntax_valid
        or not email_result.domain_valid
        or (not email_result.valid and email_result.provider_type in {"disposable", "unknown"})
    )


async def run_background_research(
    *,
    call_id: str,
    domain: str,
    agent_manager: Any,
    session_repository: Any,
    research_service_factory: Callable[[], Any],
    logger: logging.Logger,
) -> None:
    """Research the visitor company and inject the resulting context into the call."""
    start = time.time()
    try:
        exa_research = research_service_factory()
        result = await asyncio.to_thread(
            exa_research.research_company_from_domain,
            domain,
        )
        elapsed_ms = int((time.time() - start) * 1000)

        if result:
            context = VisitorCompanyContext(
                company_name=result.get("company_name", "Unknown"),
                what_they_do=result.get("what_they_do", "Not specified"),
                who_they_sell_to=result.get("who_they_sell_to", "Not specified"),
                industry=result.get("industry", "Not specified"),
                primary_users=result.get("primary_users"),
                product_type=result.get("product_type"),
                domain=domain,
                research_successful=True,
            )
            session = await session_repository.get_by_call_id(call_id)
            if session:
                session.visitor_company_context = context
                session.metadata["research_pending"] = False
                await session_repository.update_session(session)
                await agent_manager.inject_company_context(call_id, context)
                logger.info(
                    "Background research succeeded for %s (%dms)",
                    domain,
                    elapsed_ms,
                )
            return

        logger.warning(
            "Background research returned no results for %s (%dms)",
            domain,
            elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.time() - start) * 1000)
        logger.error(
            "Background research failed for %s (%dms): %s",
            domain,
            elapsed_ms,
            exc,
        )

    session = await session_repository.get_by_call_id(call_id)
    if session:
        session.metadata["research_skipped"] = True
        await session_repository.update_session(session)
        await agent_manager.skip_research(call_id)
