"""
Shared helpers for canonical prompt version metadata writes and summary generation.
"""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from json import JSONDecodeError, JSONDecoder
from typing import Any, AsyncIterator, Optional
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.prompt_version_metadata import PromptVersionMetadata
from db.models.user import User
from db.postgres.postgres_session import get_postgres_session
from db.repositories.prompt_version_metadata_repository import (
    PromptVersionMetadataRepository,
)
from prompt_optimizer.config import generate_optimizer_text, get_optimizer_llm_client

logger = logging.getLogger(__name__)


class PromptVersionSummaryContext(BaseModel):
    """Inputs used to generate version summaries."""

    source_type: Optional[str] = None
    improvement_request: Optional[str] = None
    improvement_focus_summary: Optional[str] = None
    changes_summary: Optional[str] = None
    diff_summary: Optional[str] = None
    proposed_changes: list[dict[str, Any]] = Field(default_factory=list)
    original_prompt: Optional[str] = None
    updated_prompt: Optional[str] = None
    prompt_name: Optional[str] = None
    organization_name: Optional[str] = None
    label: Optional[str] = None


class PromptVersionSummaryOutput(BaseModel):
    """Structured summary output from the summarizer."""

    summary: Optional[str] = None
    full_summary: Optional[str] = None


def build_compact_prompt_diff(
    original_prompt: Optional[str],
    updated_prompt: Optional[str],
    *,
    max_lines: int = 120,
) -> str:
    """Build a compact unified diff suitable for summarization prompts."""
    before = (original_prompt or "").splitlines()
    after = (updated_prompt or "").splitlines()
    if not before and not after:
        return ""
    diff_lines = list(
        difflib.unified_diff(
            before,
            after,
            fromfile="original",
            tofile="updated",
            lineterm="",
            n=1,
        )
    )
    if len(diff_lines) > max_lines:
        diff_lines = diff_lines[:max_lines]
        diff_lines.append("...diff truncated...")
    return "\n".join(diff_lines).strip()


class PromptVersionMetadataService:
    """Creates, reconstructs, and persists canonical version metadata."""

    def __init__(self):
        self.model = os.getenv("PROMPT_VERSION_SUMMARY_MODEL", "gpt-5.4-mini")
        self.temperature = 0.1
        self.max_output_tokens = None
        self.timeout_seconds = max(
            5.0,
            float(os.getenv("PROMPT_VERSION_SUMMARY_TIMEOUT_SECONDS", "30")),
        )
        self.reasoning_effort = (
            os.getenv("PROMPT_VERSION_SUMMARY_REASONING_EFFORT", "low").strip().lower()
            or "low"
        )
        self._json_decoder = JSONDecoder()

    async def upsert_metadata(
        self,
        *,
        organization_id: str | UUID,
        prompt_name: str,
        version: int,
        created_by_user_id: str | UUID | None = None,
        created_by: Optional[str] = None,
        summary: Optional[str] = None,
        full_summary: Optional[str] = None,
        source_type: Optional[str] = None,
        optimization_run_id: str | UUID | None = None,
        context: PromptVersionSummaryContext | dict[str, Any] | None = None,
        session: AsyncSession | None = None,
        generate_missing_summaries: bool = True,
    ) -> PromptVersionMetadata:
        """Upsert version metadata, generating summaries when needed."""
        prepared = await self.prepare_metadata_payload(
            organization_id=organization_id,
            prompt_name=prompt_name,
            version=version,
            created_by_user_id=created_by_user_id,
            created_by=created_by,
            summary=summary,
            full_summary=full_summary,
            source_type=source_type,
            optimization_run_id=optimization_run_id,
            context=context,
            session=session,
            generate_missing_summaries=generate_missing_summaries,
        )

        async with self._session_scope(session) as active_session:
            repo = PromptVersionMetadataRepository(active_session)
            record = await repo.upsert_metadata(**prepared)

            if session is None:
                await active_session.commit()

            return record

    async def prepare_metadata_payload(
        self,
        *,
        organization_id: str | UUID,
        prompt_name: str,
        version: int,
        created_by_user_id: str | UUID | None = None,
        created_by: Optional[str] = None,
        summary: Optional[str] = None,
        full_summary: Optional[str] = None,
        source_type: Optional[str] = None,
        optimization_run_id: str | UUID | None = None,
        context: PromptVersionSummaryContext | dict[str, Any] | None = None,
        session: AsyncSession | None = None,
        generate_missing_summaries: bool = True,
    ) -> dict[str, Any]:
        """Prepare normalized metadata values without writing them."""
        summary_context = self._coerce_context(
            context,
            source_type=source_type,
            prompt_name=prompt_name,
        )

        async with self._session_scope(session) as active_session:
            resolved_created_by = created_by or await self._resolve_created_by(
                active_session,
                created_by_user_id,
            )
            normalized_summary = self._normalize_provided_summary(summary)
            normalized_full_summary = self._normalize_full_summary(full_summary)

            if generate_missing_summaries and (
                not normalized_summary or not normalized_full_summary
            ):
                generated = await self._generate_summaries(summary_context)
                if not normalized_summary and generated and generated.summary:
                    normalized_summary = self._normalize_generated_summary(
                        generated.summary
                    )
                if (
                    not normalized_full_summary
                    and generated
                    and generated.full_summary
                ):
                    normalized_full_summary = self._normalize_full_summary(
                        generated.full_summary
                    )

            if not normalized_summary:
                normalized_summary = self._build_fallback_summary(summary_context)
            if not normalized_full_summary:
                normalized_full_summary = self._build_fallback_full_summary(
                    summary_context
                )

            return {
                "organization_id": organization_id,
                "prompt_name": prompt_name,
                "version": version,
                "created_by_user_id": created_by_user_id,
                "created_by": resolved_created_by or "System",
                "summary": normalized_summary,
                "full_summary": normalized_full_summary,
                "source_type": source_type or summary_context.source_type,
                "optimization_run_id": optimization_run_id,
            }

    @asynccontextmanager
    async def _session_scope(
        self,
        session: AsyncSession | None,
    ) -> AsyncIterator[AsyncSession]:
        if session is not None:
            yield session
            return

        async with get_postgres_session() as new_session:
            yield new_session

    async def _resolve_created_by(
        self,
        session: AsyncSession,
        created_by_user_id: str | UUID | None,
    ) -> Optional[str]:
        if not created_by_user_id:
            return None

        try:
            user_uuid = UUID(str(created_by_user_id))
        except (TypeError, ValueError):
            return None

        result = await session.execute(select(User).where(User.id == user_uuid))
        user = result.scalar_one_or_none()
        if not user:
            return None
        return (user.display_name or user.email or "").strip() or None

    def _coerce_context(
        self,
        context: PromptVersionSummaryContext | dict[str, Any] | None,
        *,
        source_type: Optional[str],
        prompt_name: str,
    ) -> PromptVersionSummaryContext:
        if isinstance(context, PromptVersionSummaryContext):
            coerced = context
        elif isinstance(context, dict):
            coerced = PromptVersionSummaryContext.model_validate(context)
        else:
            coerced = PromptVersionSummaryContext()

        if not coerced.prompt_name:
            coerced.prompt_name = prompt_name
        if source_type and not coerced.source_type:
            coerced.source_type = source_type
        if (
            not coerced.diff_summary
            and (coerced.original_prompt or coerced.updated_prompt)
        ):
            coerced.diff_summary = build_compact_prompt_diff(
                coerced.original_prompt,
                coerced.updated_prompt,
            )
        return coerced

    async def _generate_summaries(
        self,
        context: PromptVersionSummaryContext,
    ) -> Optional[PromptVersionSummaryOutput]:
        client = get_optimizer_llm_client()
        if client is None:
            return None

        prompt = self._build_generation_prompt(context)
        try:
            raw_text = await generate_optimizer_text(
                client,
                model=self.model,
                prompt=prompt,
                temperature=self.temperature,
                max_output_tokens=self.max_output_tokens,
                timeout_seconds=self.timeout_seconds,
                reasoning_effort=self.reasoning_effort,
            )
        except Exception as exc:
            logger.warning("Prompt version summary generation failed: %s", exc)
            return None

        if not raw_text:
            return None

        try:
            parsed = self._parse_structured_output(raw_text)
            return PromptVersionSummaryOutput.model_validate(parsed)
        except Exception as exc:
            logger.warning(
                "Prompt version summary generation returned unparsable output: %s",
                exc,
            )
            return None

    def _parse_structured_output(self, raw_text: str) -> dict[str, Any]:
        candidates = [raw_text.strip()]
        fenced_match = re.search(
            r"```(?:json)?\s*(.*?)```",
            raw_text,
            flags=re.DOTALL | re.IGNORECASE,
        )
        if fenced_match:
            candidates.insert(0, fenced_match.group(1).strip())

        for candidate in candidates:
            if not candidate:
                continue
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return parsed
            except JSONDecodeError:
                pass

            extracted = self._extract_json_object(candidate)
            if isinstance(extracted, dict):
                return extracted

        raise ValueError("No JSON object found")

    def _extract_json_object(self, text: str) -> Optional[dict[str, Any]]:
        for idx, char in enumerate(text):
            if char != "{":
                continue
            try:
                parsed, _ = self._json_decoder.raw_decode(text[idx:])
            except JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
        return None

    def _build_generation_prompt(self, context: PromptVersionSummaryContext) -> str:
        context_payload = {
            "source_type": context.source_type,
            "prompt_name": context.prompt_name,
            "organization_name": context.organization_name,
            "label": context.label,
            "improvement_request": context.improvement_request,
            "improvement_focus_summary": context.improvement_focus_summary,
            "changes_summary": context.changes_summary,
            "diff_summary": context.diff_summary,
            "proposed_changes": context.proposed_changes[:8],
        }
        return f"""You generate version-history metadata for AI prompt changes.

Return JSON with exactly these keys:
- summary: a single-line summary with 8 to 15 words
- full_summary: 1 to 3 sentences explaining what changed and why

Requirements for summary:
- single line
- 8 to 15 words
- concrete and change-focused
- no surrounding quotes

Requirements for full_summary:
- concise but informative
- mention the main behavior or wording changes
- mention the reason when available
- no bullet points

If the context is sparse, still produce the best specific answer you can.

Context JSON:
{json.dumps(context_payload, ensure_ascii=True)}
"""

    def _normalize_provided_summary(self, value: Optional[str]) -> Optional[str]:
        text = self._normalize_whitespace(value)
        if not text:
            return None
        text = text[:240].strip(" -:;,.")
        if not text:
            return None
        return text

    def _normalize_generated_summary(self, value: Optional[str]) -> Optional[str]:
        text = self._normalize_provided_summary(value)
        if not text:
            return None
        words = text.split()
        if len(words) < 8:
            return None
        if len(words) > 15:
            text = " ".join(words[:15]).strip(" -:;,.")
        if not text:
            return None
        return text

    def _normalize_short_summary(self, value: Optional[str]) -> Optional[str]:
        return self._normalize_generated_summary(value)

    def _normalize_full_summary(self, value: Optional[str]) -> Optional[str]:
        text = self._normalize_whitespace(value)
        if not text:
            return None
        return text[:1200].strip()

    def _normalize_whitespace(self, value: Optional[str]) -> str:
        if not value:
            return ""
        text = re.sub(r"\s+", " ", str(value)).strip()
        return text

    def _build_fallback_summary(
        self,
        context: PromptVersionSummaryContext,
    ) -> str:
        for candidate in (
            context.improvement_request,
            context.improvement_focus_summary,
            context.changes_summary,
        ):
            normalized = self._normalize_short_summary(candidate)
            if normalized:
                words = normalized.split()
                if len(words) >= 8:
                    return normalized

        source_templates = {
            "optimizer_apply": "Applied prompt changes for clearer buyer conversations and stronger guidance",
            "optimizer_auto": "Generated prompt improvements for clearer conversations and stronger buyer guidance",
            "db_snapshot": "Synced org prompt snapshot from latest sales agent configuration updates",
        }
        fallback = source_templates.get(
            context.source_type or "",
            "Updated prompt version with refined instructions and clearer conversation behavior",
        )
        return fallback

    def _build_fallback_full_summary(
        self,
        context: PromptVersionSummaryContext,
    ) -> str:
        parts = [
            context.improvement_request,
            context.improvement_focus_summary,
            context.changes_summary,
            context.diff_summary,
        ]
        normalized_parts = [
            self._normalize_whitespace(part)
            for part in parts
            if self._normalize_whitespace(part)
        ]
        if normalized_parts:
            text = " ".join(normalized_parts)
            return text[:1200].strip()

        source_templates = {
            "optimizer_apply": "This version applies reviewed prompt changes and preserves the approved prompt text for future comparisons.",
            "optimizer_auto": "This version was generated automatically by the prompt optimizer based on available evaluation and revision context.",
            "db_snapshot": "This version stores an org-specific prompt snapshot generated from the latest sales agent configuration.",
        }
        return source_templates.get(
            context.source_type or "",
            "This version updates the prompt with the latest available configuration and revision context.",
        )
