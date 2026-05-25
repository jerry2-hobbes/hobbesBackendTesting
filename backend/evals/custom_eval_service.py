"""
Custom evaluator service.

Provides:
- CRUD helpers for org-scoped custom evaluator sets and versions
- LLM-backed rubric scoring for eval run items
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from json import JSONDecodeError
from typing import Any, Optional

import google.genai as genai
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.eval_dataset import (
    CustomEvalCriterion,
    CustomEvalSet,
    CustomEvalSetVersion,
    EvalRun,
    EvalRunItem,
)

logger = logging.getLogger(__name__)


class CustomEvalService:
    # Per-organization limits
    MAX_ACTIVE_EVAL_SETS_PER_ORG = 1  # Only 1 set can have an active/published version
    MAX_CRITERIA_PER_VERSION = 10

    def __init__(self, session: AsyncSession):
        self.session = session
        self._gemini_client: Optional[genai.Client] = None

    @staticmethod
    def _get_custom_eval_batch_size() -> int:
        raw = (os.getenv("CUSTOM_EVAL_GENAI_BATCH_SIZE") or "6").strip()
        try:
            parsed = int(raw)
        except (TypeError, ValueError):
            return 6
        return max(1, min(parsed, 20))

    @staticmethod
    async def _gather_in_batches(coroutines: list[Any], *, batch_size: int) -> list[Any]:
        if not coroutines:
            return []

        results: list[Any] = []
        for i in range(0, len(coroutines), batch_size):
            batch = coroutines[i:i + batch_size]
            batch_results = await asyncio.gather(*batch)
            results.extend(batch_results)
        return results

    def _get_gemini_client(self) -> genai.Client:
        if self._gemini_client:
            return self._gemini_client

        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY or GOOGLE_API_KEY not configured")
        self._gemini_client = genai.Client(api_key=api_key)
        return self._gemini_client

    @staticmethod
    def _normalize_score(raw_score: Any) -> Optional[float]:
        if raw_score is None:
            return None
        try:
            score = float(raw_score)
        except (TypeError, ValueError):
            return None

        if score < 0:
            return 0.0
        if score <= 1:
            score = score * 100.0
        elif score <= 10:
            score = score * 10.0

        return max(0.0, min(score, 100.0))

    @staticmethod
    def _extract_json_from_response(text: str) -> Optional[dict[str, Any]]:
        """
        Extract a JSON object from free-form LLM output.

        Uses JSONDecoder.raw_decode scanning rather than regex slicing so nested
        JSON structures are handled correctly.
        """
        if not text:
            return None

        text = text.strip()
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except JSONDecodeError:
            pass

        decoder = json.JSONDecoder()
        for i, ch in enumerate(text):
            if ch != "{":
                continue
            try:
                parsed, _ = decoder.raw_decode(text[i:])
                if isinstance(parsed, dict):
                    return parsed
            except JSONDecodeError:
                continue

        return None

    @staticmethod
    def _parse_score_reason_response(text: str) -> tuple[Optional[float], str]:
        """Parse 'Score: <N>\\nReason: <text>' two-line format returned by
        template-based rubrics (0-100 integer scale)."""
        if not text:
            return None, ""

        score: Optional[float] = None
        reason = ""

        for line in text.strip().splitlines():
            line = line.strip()
            lower = line.lower()
            if lower.startswith("score:"):
                raw = line.split(":", 1)[1].strip()
                normalized = raw.replace(",", "")
                ratio_match = re.search(
                    r"(-?(?:\d+(?:\.\d+)?|\.\d+))\s*/\s*100(?:\.0+)?\b",
                    normalized,
                )
                if ratio_match:
                    try:
                        score = float(ratio_match.group(1))
                    except (ValueError, IndexError):
                        pass
                    continue

                percent_match = re.search(r"(-?(?:\d+(?:\.\d+)?|\.\d+))\s*%", normalized)
                if percent_match:
                    try:
                        score = float(percent_match.group(1))
                    except (ValueError, IndexError):
                        pass
                    continue

                number_match = re.search(r"-?(?:\d+(?:\.\d+)?|\.\d+)", normalized)
                if number_match:
                    try:
                        score = float(number_match.group(0))
                    except (ValueError, IndexError):
                        pass
            elif lower.startswith("reason:"):
                reason = line.split(":", 1)[1].strip()

        return score, reason

    def _is_template_rubric(self, rubric: str) -> bool:
        """Return True if the rubric is a full prompt template that contains
        the ``{{transcript}}`` placeholder."""
        return "{{transcript}}" in (rubric or "")

    @staticmethod
    def _wrap_simple_rubric(
        criterion: CustomEvalCriterion,
        output_text: str,
    ) -> str:
        """Wrap a simple rubric (without {{transcript}}) into the standard
        template format used by the EvaluatorBuilderAgent.

        This ensures all rubrics—whether builder-generated or manually
        authored—are scored on the same 0-100 scale with consistent
        Score/Reason output format.
        """
        from evals.evaluator_builder_agent import OUTPUT_INSTRUCTIONS_BLOCK

        return (
            f"OBJECTIVE\n"
            f"You are an objective evaluator for a sales conversation transcript.\n"
            f"Evaluate the conversation on: {criterion.name}\n\n"
            f"Conversation Transcript (alternating Agent/User):\n"
            f"{output_text}\n\n"
            f"EVALUATION CRITERIA\n"
            f"{criterion.rubric}\n\n"
            f"SCORING GUIDELINES (0\u2013100)\n"
            f"- 90-100: Excellent \u2014 Fully meets all aspects of the rubric\n"
            f"- 70-89: Good \u2014 Meets most aspects with minor gaps\n"
            f"- 40-69: Partial \u2014 Addresses some aspects but has notable issues\n"
            f"- 0-39: Poor \u2014 Fails to meet the rubric requirements\n\n"
            f"{OUTPUT_INSTRUCTIONS_BLOCK}"
        )

    # System instruction enforcing output format for all scoring calls
    _SCORING_SYSTEM_INSTRUCTION = (
        "You are an expert evaluator for AI sales conversations. "
        "You MUST respond with EXACTLY two lines and nothing else:\n"
        "Line 1: Score: <integer between 0 and 100>\n"
        "Line 2: Reason: <one clear sentence explaining why>\n\n"
        "Do NOT output JSON, markdown, bullet points, or any other format. "
        "ONLY the two lines above."
    )

    _MAX_SCORING_RETRIES = 2

    async def _score_item_for_criterion(
        self,
        *,
        criterion: CustomEvalCriterion,
        model_name: str,
        temperature: float,
        output_text: str,
        input_vars: dict[str, Any],
    ) -> tuple[Optional[float], str]:
        from evals.evaluator_builder_agent import OUTPUT_INSTRUCTIONS_BLOCK

        client = self._get_gemini_client()

        if self._is_template_rubric(criterion.rubric):
            # ----------------------------------------------------------
            # Template-based rubric (builder-generated, 0-100 scale)
            # ----------------------------------------------------------
            prompt = criterion.rubric.replace("{{transcript}}", output_text or "")
            # Ensure output instructions are always present at the end
            if "OUTPUT INSTRUCTIONS" not in prompt:
                prompt = prompt.rstrip() + "\n\n" + OUTPUT_INSTRUCTIONS_BLOCK
        else:
            # ----------------------------------------------------------
            # Simple/legacy rubric — wrap into standard template format
            # so scoring uses the same 0-100 scale and Score/Reason output
            # ----------------------------------------------------------
            prompt = self._wrap_simple_rubric(criterion, output_text or "")

        for attempt in range(1, self._MAX_SCORING_RETRIES + 1):
            current_prompt = prompt
            if attempt > 1:
                # On retry, append an explicit format reminder
                current_prompt = (
                    prompt.rstrip()
                    + "\n\nIMPORTANT REMINDER: You MUST output EXACTLY two lines:\n"
                    + "Score: <integer 0-100>\n"
                    + "Reason: <one sentence>\n"
                    + "Do NOT output JSON or any other format."
                )

            response = await asyncio.to_thread(
                client.models.generate_content,
                model=model_name,
                contents=current_prompt,
                config={
                    "temperature": temperature,
                    "system_instruction": self._SCORING_SYSTEM_INSTRUCTION,
                },
            )
            text = (getattr(response, "text", "") or "").strip()

            # Try Score/Reason format first (standard output)
            score, reasoning = self._parse_score_reason_response(text)
            if score is not None:
                normalized_score = self._normalize_score(score)
                if normalized_score is not None:
                    return normalized_score, reasoning

            # Fallback: try JSON (but only on the last attempt)
            if attempt >= self._MAX_SCORING_RETRIES:
                payload = self._extract_json_from_response(text)
                if payload:
                    raw_score = payload.get("score")
                    score = self._normalize_score(raw_score)
                    reasoning = str(
                        payload.get("reasoning")
                        or payload.get("reason")
                        or payload.get("comment")
                        or ""
                    ).strip()
                    return score, reasoning

            logger.warning(
                "Scoring attempt %d/%d for criterion '%s' returned non-standard format. "
                "Raw: %s",
                attempt,
                self._MAX_SCORING_RETRIES,
                criterion.key,
                text[:200],
            )

        return None, f"Failed to parse evaluator response after {self._MAX_SCORING_RETRIES} attempts: {text[:300]}"

    async def get_eval_set_for_org(
        self,
        *,
        set_id: str,
        organization_id: str,
    ) -> Optional[CustomEvalSet]:
        result = await self.session.execute(
            select(CustomEvalSet).where(
                CustomEvalSet.id == set_id,
                CustomEvalSet.organization_id == organization_id,
            )
        )
        return result.scalar_one_or_none()

    async def list_eval_sets_for_org(self, organization_id: str) -> list[CustomEvalSet]:
        result = await self.session.execute(
            select(CustomEvalSet)
            .where(CustomEvalSet.organization_id == organization_id)
            .order_by(CustomEvalSet.created_at.desc())
        )
        return list(result.scalars().all())

    async def delete_eval_set(self, custom_set: CustomEvalSet) -> None:
        """Delete an eval set and cascade to all its versions and criteria."""
        from sqlalchemy import delete as sa_delete

        versions = await self.get_versions_for_set(str(custom_set.id))
        for version in versions:
            await self.session.execute(
                sa_delete(CustomEvalCriterion).where(
                    CustomEvalCriterion.set_version_id == version.id
                )
            )
            await self.session.delete(version)
        await self.session.delete(custom_set)
        await self.session.flush()

    async def delete_set_version(self, version: CustomEvalSetVersion) -> None:
        """Delete a draft version and its criteria.

        Raises ``ValueError`` if the version is not in ``draft`` status.
        """
        if version.status != "draft":
            raise ValueError(
                f"Cannot delete a version with status '{version.status}'. "
                "Only draft versions can be deleted."
            )

        from sqlalchemy import delete as sa_delete

        await self.session.execute(
            sa_delete(CustomEvalCriterion).where(
                CustomEvalCriterion.set_version_id == version.id
            )
        )
        await self.session.delete(version)
        await self.session.flush()

    async def update_set_version(
        self,
        *,
        version: CustomEvalSetVersion,
        notes: Optional[str] = None,
        model_name: Optional[str] = None,
        temperature: Optional[float] = None,
        criteria_payloads: list[dict[str, Any]],
        user_id: Optional[str],
    ) -> tuple[CustomEvalSetVersion, list[CustomEvalCriterion]]:
        """Replace the criteria and optionally update metadata of a draft version.

        Raises ``ValueError`` if the version is not in ``draft`` status.
        """
        if version.status != "draft":
            raise ValueError(
                f"Cannot update a version with status '{version.status}'. "
                "Only draft versions can be updated."
            )

        # Update metadata fields if provided
        if notes is not None:
            version.notes = notes
        if model_name is not None:
            version.model_name = model_name
        if temperature is not None:
            version.temperature = temperature

        # Delete existing criteria
        from sqlalchemy import delete as sa_delete

        await self.session.execute(
            sa_delete(CustomEvalCriterion).where(
                CustomEvalCriterion.set_version_id == version.id
            )
        )

        # Insert new criteria
        if len(criteria_payloads) > self.MAX_CRITERIA_PER_VERSION:
            raise ValueError(
                f"Version has {len(criteria_payloads)} criteria, "
                f"which exceeds the maximum of {self.MAX_CRITERIA_PER_VERSION}."
            )
        criteria_rows: list[CustomEvalCriterion] = []
        for payload in criteria_payloads:
            row = CustomEvalCriterion(
                set_version_id=version.id,
                key=payload["key"],
                name=payload["name"],
                rubric=payload["rubric"],
                score_type=payload.get("score_type") or "integer_0_100",
                pass_threshold=payload.get("pass_threshold"),
                weight=payload.get("weight") if payload.get("weight") is not None else 1.0,
                order_index=payload.get("order_index") or 0,
                is_required=payload.get("is_required", True),
                extra_metadata=payload.get("metadata"),
                created_by_user_id=user_id,
                updated_by_user_id=user_id,
            )
            self.session.add(row)
            criteria_rows.append(row)

        await self.session.flush()
        return version, criteria_rows

    async def get_versions_for_set(self, set_id: str) -> list[CustomEvalSetVersion]:
        result = await self.session.execute(
            select(CustomEvalSetVersion)
            .where(CustomEvalSetVersion.set_id == set_id)
            .order_by(CustomEvalSetVersion.version_number.desc())
        )
        return list(result.scalars().all())

    async def get_criteria_for_version(self, version_id: str) -> list[CustomEvalCriterion]:
        result = await self.session.execute(
            select(CustomEvalCriterion)
            .where(CustomEvalCriterion.set_version_id == version_id)
            .order_by(CustomEvalCriterion.order_index.asc(), CustomEvalCriterion.created_at.asc())
        )
        return list(result.scalars().all())

    async def create_eval_set(
        self,
        *,
        organization_id: str,
        name: str,
        description: Optional[str],
        user_id: Optional[str],
    ) -> CustomEvalSet:
        custom_set = CustomEvalSet(
            organization_id=organization_id,
            name=name,
            description=description,
            created_by_user_id=user_id,
            updated_by_user_id=user_id,
        )
        self.session.add(custom_set)
        await self.session.flush()
        return custom_set

    async def create_set_version(
        self,
        *,
        custom_set: CustomEvalSet,
        notes: Optional[str],
        model_name: str,
        temperature: float,
        criteria_payloads: list[dict[str, Any]],
        user_id: Optional[str],
        copy_from_active: bool = False,
        remove_keys: list[str] | None = None,
    ) -> tuple[CustomEvalSetVersion, list[CustomEvalCriterion]]:
        max_result = await self.session.execute(
            select(func.max(CustomEvalSetVersion.version_number)).where(
                CustomEvalSetVersion.set_id == custom_set.id
            )
        )
        current_max = max_result.scalar_one()
        next_version = int(current_max or 0) + 1

        set_version = CustomEvalSetVersion(
            set_id=custom_set.id,
            version_number=next_version,
            status="draft",
            model_name=model_name,
            temperature=temperature,
            notes=notes,
            created_by_user_id=user_id,
        )
        self.session.add(set_version)
        await self.session.flush()

        if copy_from_active and custom_set.active_version_id:
            source_criteria = await self.get_criteria_for_version(str(custom_set.active_version_id))

            # Build a dict keyed by criterion key for merge
            merged: dict[str, dict[str, Any]] = {}
            for criterion in source_criteria:
                merged[criterion.key] = {
                    "key": criterion.key,
                    "name": criterion.name,
                    "rubric": criterion.rubric,
                    "score_type": criterion.score_type,
                    "pass_threshold": criterion.pass_threshold,
                    "weight": criterion.weight,
                    "order_index": criterion.order_index,
                    "is_required": criterion.is_required,
                    "metadata": criterion.extra_metadata,
                }

            # Remove keys first
            for key in (remove_keys or []):
                merged.pop(key, None)

            # Overlay/append provided criteria (overwrites matching keys)
            for payload in criteria_payloads:
                merged[payload["key"]] = payload

            criteria_payloads = list(merged.values())
        elif copy_from_active and not custom_set.active_version_id and not criteria_payloads:
            # No active version to copy from and no criteria provided — empty version
            pass

        criteria_rows: list[CustomEvalCriterion] = []
        if len(criteria_payloads) > self.MAX_CRITERIA_PER_VERSION:
            raise ValueError(
                f"Version has {len(criteria_payloads)} criteria, "
                f"which exceeds the maximum of {self.MAX_CRITERIA_PER_VERSION}."
            )
        for payload in criteria_payloads:
            row = CustomEvalCriterion(
                set_version_id=set_version.id,
                key=payload["key"],
                name=payload["name"],
                rubric=payload["rubric"],
                score_type=payload.get("score_type") or "integer_0_100",
                pass_threshold=payload.get("pass_threshold"),
                weight=payload.get("weight") if payload.get("weight") is not None else 1.0,
                order_index=payload.get("order_index") or 0,
                is_required=payload.get("is_required", True),
                extra_metadata=payload.get("metadata"),
                created_by_user_id=user_id,
                updated_by_user_id=user_id,
            )
            self.session.add(row)
            criteria_rows.append(row)

        await self.session.flush()
        return set_version, criteria_rows

    async def publish_version(
        self,
        *,
        custom_set: CustomEvalSet,
        version: CustomEvalSetVersion,
        user_id: Optional[str],
    ) -> None:
        now = datetime.now(timezone.utc)
        organization_id = str(custom_set.organization_id)

        # Archive the previous version within THIS set (if any)
        if custom_set.active_version_id and str(custom_set.active_version_id) != str(version.id):
            previous_result = await self.session.execute(
                select(CustomEvalSetVersion).where(
                    CustomEvalSetVersion.id == custom_set.active_version_id
                )
            )
            previous_version = previous_result.scalar_one_or_none()
            if previous_version and previous_version.status == "published":
                previous_version.status = "archived"
                previous_version.archived_at = now

        # Enforce 1-active-set limit: deactivate OTHER sets for this org
        other_active_sets = await self.session.execute(
            select(CustomEvalSet).where(
                CustomEvalSet.organization_id == organization_id,
                CustomEvalSet.id != custom_set.id,
                CustomEvalSet.active_version_id.isnot(None),
            )
        )
        for other_set in other_active_sets.scalars().all():
            # Archive the active version of the other set
            if other_set.active_version_id:
                other_ver_result = await self.session.execute(
                    select(CustomEvalSetVersion).where(
                        CustomEvalSetVersion.id == other_set.active_version_id
                    )
                )
                other_ver = other_ver_result.scalar_one_or_none()
                if other_ver and other_ver.status == "published":
                    other_ver.status = "archived"
                    other_ver.archived_at = now
                    logger.info(
                        "Archived version %s of set %s (org %s) — "
                        "only 1 active eval set allowed per org",
                        other_ver.id,
                        other_set.id,
                        organization_id,
                    )
            other_set.active_version_id = None

        version.status = "published"
        version.published_at = now
        custom_set.active_version_id = version.id
        custom_set.updated_by_user_id = user_id

    async def get_version_for_org(
        self,
        *,
        version_id: str,
        organization_id: str,
    ) -> tuple[CustomEvalSet, CustomEvalSetVersion, list[CustomEvalCriterion]] | tuple[None, None, None]:
        result = await self.session.execute(
            select(CustomEvalSetVersion, CustomEvalSet)
            .join(CustomEvalSet, CustomEvalSet.id == CustomEvalSetVersion.set_id)
            .where(
                CustomEvalSetVersion.id == version_id,
                CustomEvalSet.organization_id == organization_id,
            )
        )
        row = result.first()
        if not row:
            return None, None, None

        version, custom_set = row
        criteria = await self.get_criteria_for_version(str(version.id))
        return custom_set, version, criteria

    @staticmethod
    def _build_trace_score_name(*, set_name: str, criterion_key: str) -> str:
        set_slug = re.sub(r"[^a-z0-9]+", "_", (set_name or "").strip().lower()).strip("_")
        if not set_slug:
            set_slug = "set"
        return f"custom::{set_slug}::{criterion_key}"

    async def list_active_versions_for_org(
        self,
        *,
        organization_id: str,
    ) -> list[tuple[CustomEvalSet, CustomEvalSetVersion]]:
        result = await self.session.execute(
            select(CustomEvalSet, CustomEvalSetVersion)
            .join(
                CustomEvalSetVersion,
                CustomEvalSetVersion.id == CustomEvalSet.active_version_id,
            )
            .where(
                CustomEvalSet.organization_id == organization_id,
                CustomEvalSet.active_version_id.isnot(None),
                CustomEvalSetVersion.status == "published",
            )
            .order_by(CustomEvalSet.created_at.asc())
        )
        return list(result.all())

    async def evaluate_trace_with_active_evaluators(
        self,
        *,
        organization_id: str,
        output_text: str,
        input_vars: Optional[dict[str, Any]] = None,
        select_criteria_keys: Optional[list[str]] = None,
    ) -> list[dict[str, Any]]:
        active_versions = await self.list_active_versions_for_org(
            organization_id=organization_id,
        )
        if not active_versions:
            return []

        criteria_filter = set(select_criteria_keys) if select_criteria_keys else None
        eval_jobs: list[tuple[CustomEvalSet, CustomEvalSetVersion, CustomEvalCriterion]] = []
        for custom_set, version in active_versions:
            criteria = await self.get_criteria_for_version(str(version.id))
            if not criteria:
                continue

            for criterion in criteria:
                if criteria_filter and criterion.key not in criteria_filter:
                    continue
                eval_jobs.append((custom_set, version, criterion))

        if not eval_jobs:
            return []

        async def _score_trace_job(
            *,
            custom_set: CustomEvalSet,
            version: CustomEvalSetVersion,
            criterion: CustomEvalCriterion,
        ) -> dict[str, Any]:
            score_value: Optional[float] = None
            reasoning = ""
            try:
                score_value, reasoning = await self._score_item_for_criterion(
                    criterion=criterion,
                    model_name=version.model_name,
                    temperature=version.temperature,
                    output_text=output_text,
                    input_vars=input_vars or {},
                )
            except Exception as exc:
                logger.warning(
                    "Custom trace evaluator failed for org %s set %s criterion %s: %s",
                    organization_id,
                    custom_set.id,
                    criterion.key,
                    exc,
                )
                reasoning = f"Custom evaluator error: {exc}"

            return {
                "score_name": self._build_trace_score_name(
                    set_name=custom_set.name,
                    criterion_key=criterion.key,
                ),
                "score_value": score_value,
                "reasoning": reasoning,
                "custom_eval_set_id": str(custom_set.id),
                "custom_eval_set_name": custom_set.name,
                "custom_eval_set_version_id": str(version.id),
                "criterion_key": criterion.key,
                "criterion_name": criterion.name,
                "pass_threshold": criterion.pass_threshold,
            }

        batch_size = self._get_custom_eval_batch_size()
        coroutines = [
            _score_trace_job(custom_set=custom_set, version=version, criterion=criterion)
            for custom_set, version, criterion in eval_jobs
        ]
        return await self._gather_in_batches(coroutines, batch_size=batch_size)

    async def score_run_with_custom_evaluators(
        self,
        *,
        run: EvalRun,
        organization_id: str,
    ) -> dict[str, list[float]]:
        """
        Execute custom evaluator criteria and merge scores into run items.

        Returns:
            Dict[evaluator_key, list[score]]
        """
        if not run.custom_eval_set_version_id:
            return {}

        custom_set, version, criteria = await self.get_version_for_org(
            version_id=str(run.custom_eval_set_version_id),
            organization_id=organization_id,
        )
        if not custom_set or not version:
            logger.warning(
                "Run %s references missing/unauthorized custom evaluator version %s",
                run.id,
                run.custom_eval_set_version_id,
            )
            return {}
        if not criteria:
            logger.info("Custom evaluator version %s has no criteria; skipping", version.id)
            return {}

        items_result = await self.session.execute(
            select(EvalRunItem).where(EvalRunItem.run_id == str(run.id))
        )
        run_items = list(items_result.scalars().all())
        if not run_items:
            return {}

        score_jobs: list[tuple[EvalRunItem, CustomEvalCriterion]] = []
        for item in run_items:
            for criterion in criteria:
                score_jobs.append((item, criterion))

        if not score_jobs:
            return {}

        async def _score_run_job(
            *,
            item: EvalRunItem,
            criterion: CustomEvalCriterion,
        ) -> tuple[str, str, Optional[float], str, CustomEvalCriterion]:
            score_value: Optional[float] = None
            reasoning = ""
            score_key = f"custom::{criterion.key}"

            try:
                score_value, reasoning = await self._score_item_for_criterion(
                    criterion=criterion,
                    model_name=version.model_name,
                    temperature=version.temperature,
                    output_text=item.output or "",
                    input_vars=item.input_vars or {},
                )
            except Exception as exc:
                logger.warning(
                    "Custom evaluator failed for run %s item %s criterion %s: %s",
                    run.id,
                    item.id,
                    criterion.key,
                    exc,
                )
                reasoning = f"Custom evaluator error: {exc}"

            return str(item.id), score_key, score_value, reasoning, criterion

        batch_size = self._get_custom_eval_batch_size()
        coroutines = [
            _score_run_job(item=item, criterion=criterion)
            for item, criterion in score_jobs
        ]
        scored_results = await self._gather_in_batches(coroutines, batch_size=batch_size)

        all_scores: dict[str, list[float]] = {}
        item_scores: dict[str, dict[str, Any]] = {
            str(item.id): dict(item.scores or {})
            for item in run_items
        }
        analytics_events: list[dict[str, Any]] = []

        for item_id, score_key, score_value, reasoning, criterion in scored_results:
            current_scores = item_scores.setdefault(item_id, {})
            current_scores[score_key] = {
                "score": score_value,
                "reasoning": reasoning,
                "source": "custom_eval",
                "custom_eval_set_id": str(custom_set.id),
                "custom_eval_set_version_id": str(version.id),
                "criterion_key": criterion.key,
                "criterion_name": criterion.name,
            }
            if score_value is not None:
                all_scores.setdefault(score_key, []).append(score_value)
                run_item = next((item for item in run_items if str(item.id) == item_id), None)
                trace_id = None
                trace_created_at = None
                if run_item is not None:
                    trace_id = run_item.trace_id or run_item.langfuse_trace_id or f"eval-run-item:{run_item.id}"
                    trace_created_at = (
                        run_item.completed_at
                        or run_item.started_at
                        or run.completed_at
                        or run.started_at
                        or run.created_at
                    )
                if trace_id and trace_created_at:
                    analytics_events.append(
                        {
                            "trace_id": trace_id,
                            "score_name": score_key,
                            "score_value": score_value,
                            "reasoning": reasoning,
                            "criterion_key": criterion.key,
                            "criterion_name": criterion.name,
                            "set_id": str(custom_set.id),
                            "version_id": str(version.id),
                            "pass_threshold": criterion.pass_threshold,
                            "trace_created_at": trace_created_at,
                            "data_source": "eval",
                            "source_run_id": None,
                        }
                    )

        now = datetime.now(timezone.utc)
        for item in run_items:
            item.scores = item_scores.get(str(item.id), {})
            item.updated_at = now

        await self.session.flush()

        if analytics_events:
            from .performance_service import PerformanceService

            performance_service = PerformanceService(self.session)
            try:
                await performance_service.persist_score_events(
                    organization_id=organization_id,
                    score_events=analytics_events,
                )
            except Exception as exc:
                logger.warning(
                    "Failed to persist eval analytics for run %s: %s",
                    run.id,
                    exc,
                )

        # ── Post custom scores to Langfuse so they appear in the UI ──────────
        try:
            from evaluators.langfuse_evaluator_service import _get_langfuse_client
            lf_client = _get_langfuse_client()
            if lf_client:
                _post_fn = getattr(lf_client, "score", None) or getattr(lf_client, "create_score", None)
                if _post_fn:
                    for item in run_items:
                        lf_trace_id = item.langfuse_trace_id or item.trace_id
                        if not lf_trace_id:
                            continue
                        lf_obs_id = (item.input_vars or {}).get("_langfuse_observation_id") if isinstance(item.input_vars, dict) else None
                        item_scores = item.scores or {}
                        for criterion in criteria:
                            score_key = f"custom::{criterion.key}"
                            entry = item_scores.get(score_key)
                            if not isinstance(entry, dict) or entry.get("score") is None:
                                continue
                            try:
                                score_kwargs = dict(
                                    trace_id=lf_trace_id,
                                    name=score_key,
                                    value=float(entry["score"]),
                                    data_type="NUMERIC",
                                    comment=(entry.get("reasoning") or "")[:500],
                                )
                                if lf_obs_id:
                                    score_kwargs["observation_id"] = lf_obs_id
                                _post_fn(**score_kwargs)
                            except Exception as _post_err:
                                logger.warning(
                                    "Failed to post custom score '%s' to Langfuse trace %s: %s",
                                    score_key, lf_trace_id, _post_err,
                                )
                    lf_client.flush()
        except Exception as _lf_err:
            logger.warning("Langfuse score posting skipped: %s", _lf_err)

        return all_scores
