"""
Helpers for review-gating newly segmented video assets before prompt updates.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
import logging
import os
import re
from typing import Any, Iterable

import google.genai as genai
from google.genai import types
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


# Per-LLM-call timeout for the batched prompt-review recommendation. If a
# single Gemini call hangs, the group falls back to the heuristic payload
# instead of dragging the whole step (and the Step Functions task) over
# its own timeout. Override via env for testing.
_DEFAULT_LLM_CALL_TIMEOUT_S = 60.0


PROMPT_REVIEW_KEY = "prompt_review"
PROMPT_REVIEW_STATUS_PENDING = "review_pending"
PROMPT_REVIEW_STATUS_APPROVED = "prompt_approved"
PROMPT_REVIEW_STATUS_LIBRARY_ONLY = "library_only"
PROMPT_REVIEW_STATUS_IGNORED = "ignored"

PROMPT_REVIEW_ACTION_NEW = "new_candidate"
PROMPT_REVIEW_ACTION_DUPLICATE = "possible_duplicate"
PROMPT_REVIEW_ACTION_REPLACE = "possible_replacement"
PROMPT_REVIEW_ACTION_LIBRARY_ONLY = "library_only_candidate"

PROMPT_REVIEW_DECISION_APPROVE = "approve"
PROMPT_REVIEW_DECISION_REPLACE_MATCHED = "replace_matched"
PROMPT_REVIEW_DECISION_LIBRARY_ONLY = "library_only"
PROMPT_REVIEW_DECISION_IGNORE = "ignore"

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "for",
    "from",
    "how",
    "in",
    "into",
    "of",
    "on",
    "or",
    "the",
    "this",
    "to",
    "with",
}


class _PromptReviewChoice(BaseModel):
    recommended_action: str = Field(
        ...,
        pattern="^(new_candidate|possible_duplicate|possible_replacement|library_only_candidate)$",
    )
    matched_segment_id: str | None = None
    confidence: float = Field(..., ge=0.0, le=1.0)
    reason: str = Field(..., min_length=1, max_length=400)


class _BatchSegmentChoice(BaseModel):
    """Per-segment classification inside a batch LLM response."""

    segment_id: str
    recommended_action: str = Field(
        ...,
        pattern="^(new_candidate|possible_duplicate|possible_replacement|library_only_candidate)$",
    )
    matched_segment_id: str | None = None
    confidence: float = Field(..., ge=0.0, le=1.0)
    reason: str = Field(..., min_length=1, max_length=400)


class _BatchPromptReviewResult(BaseModel):
    """Wrapper returned by the batch LLM call."""

    classifications: list[_BatchSegmentChoice]


def get_prompt_review(custom_metadata: Any) -> dict[str, Any]:
    """Return the prompt review payload if present."""
    if not isinstance(custom_metadata, dict):
        return {}
    review = custom_metadata.get(PROMPT_REVIEW_KEY)
    return review if isinstance(review, dict) else {}


def is_prompt_approved_for_catalog(custom_metadata: Any) -> bool:
    """
    Decide whether a segment should appear in the prompt-facing segment catalog.

    Legacy segments without review metadata stay visible so existing prompt behavior
    does not break when this workflow ships.
    """
    review = get_prompt_review(custom_metadata)
    status = review.get("status")
    if not status:
        return True
    return status == PROMPT_REVIEW_STATUS_APPROVED


def merge_prompt_review(custom_metadata: Any, review: dict[str, Any]) -> dict[str, Any]:
    """Merge review metadata into a segment custom_metadata payload."""
    merged = dict(custom_metadata or {})
    merged[PROMPT_REVIEW_KEY] = review
    return merged


def build_review_decision(
    current_review: Any,
    *,
    decision: str,
    reviewer_id: str,
) -> dict[str, Any]:
    """Apply a reviewer decision to the stored prompt review payload."""
    review = dict(current_review or {})
    reviewed_at = datetime.now(timezone.utc).isoformat()

    status_map = {
        PROMPT_REVIEW_DECISION_APPROVE: PROMPT_REVIEW_STATUS_APPROVED,
        PROMPT_REVIEW_DECISION_REPLACE_MATCHED: PROMPT_REVIEW_STATUS_APPROVED,
        PROMPT_REVIEW_DECISION_LIBRARY_ONLY: PROMPT_REVIEW_STATUS_LIBRARY_ONLY,
        PROMPT_REVIEW_DECISION_IGNORE: PROMPT_REVIEW_STATUS_IGNORED,
    }

    status = status_map.get(decision)
    if not status:
        raise ValueError(f"Unsupported prompt review decision: {decision}")

    review.update(
        {
            "status": status,
            "review_decision": decision,
            "reviewed_by": reviewer_id,
            "reviewed_at": reviewed_at,
        }
    )
    return review


@dataclass
class _ComparableSegment:
    id: str
    label: str
    description: str
    transcript: str
    tags: list[str]
    playlist_group: str | None = None


class PromptReviewRecommendationService:
    """Generate prompt-review suggestions for newly created segments."""

    def __init__(
        self,
        *,
        llm_client: Any | None = None,
        model: str | None = None,
    ) -> None:
        self.model = model or os.getenv("PROMPT_REVIEW_MODEL", "gemini-2.5-flash")
        self._llm_client = llm_client

    async def build_review_updates(
        self,
        *,
        new_segments: Iterable[Any],
        existing_segments: Iterable[Any],
    ) -> dict[str, dict[str, Any]]:
        new_items = [self._coerce_segment(segment) for segment in new_segments]
        new_ids = {item.id for item in new_items}
        existing_items = [
            self._coerce_segment(segment)
            for segment in existing_segments
            if str(getattr(segment, "id", "")) not in new_ids
            and is_prompt_approved_for_catalog(getattr(segment, "custom_metadata", None))
        ]

        # Build per-group index so comparisons are scoped when groups exist.
        has_groups = any(item.playlist_group for item in existing_items)
        existing_by_group: dict[str | None, list[_ComparableSegment]] = {}
        if has_groups:
            for item in existing_items:
                existing_by_group.setdefault(item.playlist_group, []).append(item)
        else:
            existing_by_group[None] = existing_items

        generated_at = datetime.now(timezone.utc).isoformat()
        llm_client = self._get_llm_client()
        updates: dict[str, dict[str, Any]] = {}

        # ── Phase 1: heuristic pass (fast, per-segment) ──
        # Also collect LLM-eligible segments grouped by their comparison
        # pool key so we can batch a single LLM call per group.
        heuristic_payloads: dict[str, dict[str, Any]] = {}
        # Maps a group key → list of (item, shortlisted_candidates) tuples
        llm_groups: dict[str | None, list[tuple[_ComparableSegment, list[_ComparableSegment]]]] = {}

        for item in new_items:
            # Scope comparison to same playlist group when groups exist.
            if has_groups and item.playlist_group:
                compare_pool = existing_by_group.get(item.playlist_group, [])
                group_key: str | None = item.playlist_group
            else:
                compare_pool = existing_items
                group_key = None
            matched, score = self._best_match(item, compare_pool)
            heuristic_action, heuristic_reason = self._recommendation_for(item, matched, score)
            effective_match = (
                matched
                if heuristic_action in {PROMPT_REVIEW_ACTION_DUPLICATE, PROMPT_REVIEW_ACTION_REPLACE}
                else None
            )

            payload = {
                "status": PROMPT_REVIEW_STATUS_PENDING,
                "recommended_action": heuristic_action,
                "matched_segment_id": effective_match.id if effective_match else None,
                "matched_segment_label": effective_match.label if effective_match else None,
                "reason": heuristic_reason,
                "confidence": round(score, 3),
                "generated_at": generated_at,
            }
            heuristic_payloads[item.id] = payload

            if llm_client and self._has_substantive_content(item):
                shortlisted = self._shortlist_candidates(item, compare_pool)
                if shortlisted:
                    llm_groups.setdefault(group_key, []).append((item, shortlisted))

        # ── Phase 2: batched LLM pass (one call per group, run concurrently) ──
        # Each group is an independent Gemini call. Running them sequentially
        # makes the step's latency scale linearly with the number of playlist
        # groups, which is the main driver of Step Functions timeouts here.
        # Run them with asyncio.gather + per-call timeout so a single slow or
        # hung Gemini call falls back to the heuristic payload instead of
        # dragging the whole step over its TimeoutSeconds.
        if llm_client and llm_groups:
            try:
                timeout_s = float(
                    os.getenv("PROMPT_REVIEW_LLM_TIMEOUT_S", _DEFAULT_LLM_CALL_TIMEOUT_S)
                )
            except (TypeError, ValueError):
                timeout_s = _DEFAULT_LLM_CALL_TIMEOUT_S

            group_keys: list[str | None] = []
            group_tasks: list[Any] = []
            for group_key, items_with_candidates in llm_groups.items():
                # Deduplicate candidate pool across all segments in this group.
                all_candidates_map: dict[str, _ComparableSegment] = {}
                for _, shortlisted in items_with_candidates:
                    for cand in shortlisted:
                        all_candidates_map[cand.id] = cand
                all_candidates = list(all_candidates_map.values())
                targets = [item for item, _ in items_with_candidates]

                group_keys.append(group_key)
                group_tasks.append(
                    asyncio.wait_for(
                        self._batch_llm_recommendation(
                            client=llm_client,
                            targets=targets,
                            candidates=all_candidates,
                        ),
                        timeout=timeout_s,
                    )
                )

            group_results = await asyncio.gather(*group_tasks, return_exceptions=True)

            for group_key, llm_results in zip(group_keys, group_results):
                if isinstance(llm_results, asyncio.TimeoutError):
                    logger.warning(
                        "[PROMPT_REVIEW] Batch LLM recommendation timed out (>%.1fs) for group %s; using heuristic fallback",
                        timeout_s,
                        group_key,
                    )
                    continue
                if isinstance(llm_results, BaseException):
                    logger.warning(
                        "[PROMPT_REVIEW] Batch LLM recommendation failed for group %s; using heuristic fallback",
                        group_key,
                        exc_info=llm_results,
                    )
                    continue
                for seg_id, llm_payload in llm_results.items():
                    heuristic_payloads[seg_id] = {
                        "status": PROMPT_REVIEW_STATUS_PENDING,
                        "recommended_action": llm_payload["recommended_action"],
                        "matched_segment_id": llm_payload.get("matched_segment_id"),
                        "matched_segment_label": self._matched_label(
                            llm_payload.get("matched_segment_id"),
                            existing_items,
                        ),
                        "reason": llm_payload["reason"],
                        "confidence": round(float(llm_payload["confidence"]), 3),
                        "generated_at": generated_at,
                    }

        updates = heuristic_payloads
        return updates

    def _get_llm_client(self) -> Any | None:
        if self._llm_client is not None:
            return self._llm_client
        try:
            api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
            if not api_key:
                return None
            self._llm_client = genai.Client(api_key=api_key)
        except Exception:
            return None
        return self._llm_client

    def _best_match(
        self,
        target: _ComparableSegment,
        candidates: list[_ComparableSegment],
    ) -> tuple[_ComparableSegment | None, float]:
        best_segment: _ComparableSegment | None = None
        best_score = 0.0
        for candidate in candidates:
            score = self._similarity(target, candidate)
            if score > best_score:
                best_segment = candidate
                best_score = score
        return best_segment, best_score

    def _recommendation_for(
        self,
        segment: _ComparableSegment,
        matched: _ComparableSegment | None,
        score: float,
    ) -> tuple[str, str]:
        if not self._has_substantive_content(segment):
            return (
                PROMPT_REVIEW_ACTION_LIBRARY_ONLY,
                "Segment is too sparse to suggest a prompt update automatically.",
            )

        if not matched:
            return (
                PROMPT_REVIEW_ACTION_NEW,
                "No similar prompt-backed segment was found for this topic.",
            )

        if score >= 0.78:
            return (
                PROMPT_REVIEW_ACTION_DUPLICATE,
                f"Looks very similar to existing segment '{matched.label or 'Untitled'}'.",
            )

        if score >= 0.52:
            return (
                PROMPT_REVIEW_ACTION_REPLACE,
                f"Overlaps with existing segment '{matched.label or 'Untitled'}' and may be a replacement or refresh.",
            )

        return (
            PROMPT_REVIEW_ACTION_NEW,
            "Covers a distinct enough flow to review as a new prompt candidate.",
        )

    async def _batch_llm_recommendation(
        self,
        *,
        client: Any,
        targets: list[_ComparableSegment],
        candidates: list[_ComparableSegment],
    ) -> dict[str, dict[str, Any]]:
        """Classify *all* targets against candidates in a single LLM call.

        Returns a mapping of ``segment_id`` → classification dict for every
        target that the LLM successfully classified.  Segments not present in
        the response are silently skipped (heuristic fallback will be used).

        Falls back to per-segment ``_llm_recommendation`` calls when the
        client does not expose the native ``aio`` interface (e.g. in tests).
        """
        if not candidates or not targets:
            return {}

        # Legacy / test clients that only expose generate_pydantic – fall back
        # to per-segment calls so the existing test contract is honoured.
        if not hasattr(client, "aio"):
            out: dict[str, dict[str, Any]] = {}
            for target in targets:
                result = await self._llm_recommendation(
                    client=client, target=target, candidates=candidates,
                )
                if result:
                    out[target.id] = result
            return out

        prompt = self._build_batch_llm_prompt(targets, candidates)
        candidate_ids = {c.id for c in candidates}
        target_ids = {t.id for t in targets}

        result = await client.aio.models.generate_content(
            model=self.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.1,
                response_mime_type="application/json",
                response_schema=_BatchPromptReviewResult,
            ),
        )
        if not result or not result.text:
            return {}

        batch = _BatchPromptReviewResult.model_validate_json(result.text)
        out: dict[str, dict[str, Any]] = {}
        for choice in batch.classifications:
            if choice.segment_id not in target_ids:
                continue
            parsed = choice.model_dump()
            del parsed["segment_id"]
            # Validate matched_segment_id references an actual candidate.
            mid = parsed.get("matched_segment_id")
            if mid and mid not in candidate_ids:
                parsed["matched_segment_id"] = None
            out[choice.segment_id] = parsed
        return out

    async def _llm_recommendation(
        self,
        *,
        client: Any,
        target: _ComparableSegment,
        candidates: list[_ComparableSegment],
    ) -> dict[str, Any] | None:
        if not candidates:
            return None

        prompt = self._build_llm_prompt(target, candidates)
        if hasattr(client, "generate_pydantic"):
            response = await client.generate_pydantic(
                prompt,
                _PromptReviewChoice,
                model=self.model,
            )
            parsed = response.parsed
            if isinstance(parsed, BaseModel):
                parsed = parsed.model_dump()
        else:
            result = await client.aio.models.generate_content(
                model=self.model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    response_mime_type="application/json",
                    response_schema=_PromptReviewChoice,
                ),
            )
            if not result or not result.text:
                return None
            parsed = _PromptReviewChoice.model_validate_json(result.text).model_dump()
        matched_segment_id = parsed.get("matched_segment_id")
        if matched_segment_id and matched_segment_id not in {candidate.id for candidate in candidates}:
            parsed["matched_segment_id"] = None
        return parsed

    def _build_batch_llm_prompt(
        self,
        targets: list[_ComparableSegment],
        candidates: list[_ComparableSegment],
    ) -> str:
        """Build a prompt that classifies *all* targets in one shot."""
        target_lines = []
        for target in targets:
            target_lines.append(
                "\n".join(
                    [
                        f"- segment_id: {target.id}",
                        f"  label: {target.label or '(none)'}",
                        f"  description: {target.description or '(none)'}",
                        f"  transcript_excerpt: {(target.transcript or '(none)')[:280]}",
                        f"  tags: {', '.join(target.tags) if target.tags else '(none)'}",
                    ]
                )
            )

        candidate_lines = []
        for candidate in candidates:
            candidate_lines.append(
                "\n".join(
                    [
                        f"- segment_id: {candidate.id}",
                        f"  label: {candidate.label or '(none)'}",
                        f"  description: {candidate.description or '(none)'}",
                        f"  transcript_excerpt: {(candidate.transcript or '(none)')[:280]}",
                        f"  tags: {', '.join(candidate.tags) if candidate.tags else '(none)'}",
                    ]
                )
            )

        return (
            "You are deciding how newly created product-demo segments should be curated.\n"
            f"There are {len(targets)} new segment(s) to classify and {len(candidates)} existing catalog segment(s) to compare against.\n\n"
            "For EACH new segment, classify it as exactly one of:\n"
            "- new_candidate: distinct enough to add as a new catalog segment\n"
            "- possible_duplicate: essentially the same as an existing prompt-backed segment\n"
            "- possible_replacement: same general topic or workflow, but likely a refreshed/better replacement\n"
            "- library_only_candidate: useful clip, but not a good prompt-backed catalog segment\n\n"
            "Rules:\n"
            "- Only return possible_duplicate or possible_replacement if one of the provided candidates is a real match.\n"
            "- Use possible_duplicate when the flow and teaching value are basically the same.\n"
            "- Use possible_replacement when the new clip covers the same workflow but looks newer, clearer, or more canonical.\n"
            "- Use library_only_candidate when the clip is narrow, sparse, transitional, or not useful as a catalog item.\n"
            "- Confidence should be 0 to 1.\n"
            "- Reason should be concise and specific.\n"
            "- You MUST return one classification per new segment, using the segment_id to identify it.\n\n"
            "New segments to classify:\n"
            + "\n\n".join(target_lines)
            + "\n\nExisting prompt-backed catalog segments:\n"
            + "\n\n".join(candidate_lines)
        )

    def _build_llm_prompt(
        self,
        target: _ComparableSegment,
        candidates: list[_ComparableSegment],
    ) -> str:
        candidate_lines = []
        for candidate in candidates:
            candidate_lines.append(
                "\n".join(
                    [
                        f"- segment_id: {candidate.id}",
                        f"  label: {candidate.label or '(none)'}",
                        f"  description: {candidate.description or '(none)'}",
                        f"  transcript_excerpt: {(candidate.transcript or '(none)')[:280]}",
                        f"  tags: {', '.join(candidate.tags) if candidate.tags else '(none)'}",
                    ]
                )
            )

        return (
            "You are deciding how a newly created product-demo segment should be curated.\n"
            "Classify the new segment as exactly one of:\n"
            "- new_candidate: distinct enough to add as a new catalog segment\n"
            "- possible_duplicate: essentially the same as an existing prompt-backed segment\n"
            "- possible_replacement: same general topic or workflow, but likely a refreshed/better replacement\n"
            "- library_only_candidate: useful clip, but not a good prompt-backed catalog segment\n\n"
            "Rules:\n"
            "- Only return possible_duplicate or possible_replacement if one of the provided candidates is a real match.\n"
            "- Use possible_duplicate when the flow and teaching value are basically the same.\n"
            "- Use possible_replacement when the new clip covers the same workflow but looks newer, clearer, or more canonical.\n"
            "- Use library_only_candidate when the clip is narrow, sparse, transitional, or not useful as a catalog item.\n"
            "- Confidence should be 0 to 1.\n"
            "- Reason should be concise and specific.\n\n"
            f"New segment:\n"
            f"- segment_id: {target.id}\n"
            f"- label: {target.label or '(none)'}\n"
            f"- description: {target.description or '(none)'}\n"
            f"- transcript_excerpt: {(target.transcript or '(none)')[:280]}\n"
            f"- tags: {', '.join(target.tags) if target.tags else '(none)'}\n\n"
            "Existing prompt-backed candidates:\n"
            + "\n\n".join(candidate_lines)
        )

    def _shortlist_candidates(
        self,
        target: _ComparableSegment,
        candidates: list[_ComparableSegment],
        *,
        limit: int = 5,
    ) -> list[_ComparableSegment]:
        ranked = sorted(
            candidates,
            key=lambda candidate: self._similarity(target, candidate),
            reverse=True,
        )
        shortlisted = [candidate for candidate in ranked[:limit] if self._similarity(target, candidate) > 0.15]
        return shortlisted

    def _similarity(self, left: _ComparableSegment, right: _ComparableSegment) -> float:
        left_label = self._normalize_text(left.label)
        right_label = self._normalize_text(right.label)
        label_similarity = SequenceMatcher(None, left_label, right_label).ratio()

        left_tokens = self._tokenize(" ".join((left.label, left.description, left.transcript)))
        right_tokens = self._tokenize(" ".join((right.label, right.description, right.transcript)))
        text_overlap = self._jaccard_similarity(left_tokens, right_tokens)

        tag_overlap = self._jaccard_similarity(
            {self._normalize_text(tag) for tag in left.tags if tag},
            {self._normalize_text(tag) for tag in right.tags if tag},
        )

        return (0.55 * label_similarity) + (0.3 * text_overlap) + (0.15 * tag_overlap)

    def _coerce_segment(self, segment: Any) -> _ComparableSegment:
        from voice_pipeline.content_variants import resolve_segment_playlist_group

        return _ComparableSegment(
            id=str(getattr(segment, "id")),
            label=(getattr(segment, "label", None) or "").strip(),
            description=(getattr(segment, "description", None) or "").strip(),
            transcript=(getattr(segment, "speech_transcript", None) or "").strip()[:400],
            tags=list(getattr(segment, "tags", None) or []),
            playlist_group=resolve_segment_playlist_group(segment),
        )

    def _normalize_text(self, value: str) -> str:
        return " ".join(_TOKEN_RE.findall((value or "").lower()))

    def _tokenize(self, value: str) -> set[str]:
        return {
            token
            for token in _TOKEN_RE.findall((value or "").lower())
            if token not in _STOPWORDS
        }

    def _jaccard_similarity(self, left: set[str], right: set[str]) -> float:
        if not left or not right:
            return 0.0
        union = left | right
        if not union:
            return 0.0
        return len(left & right) / len(union)

    def _has_substantive_content(self, segment: _ComparableSegment) -> bool:
        return bool(segment.label or segment.description or segment.transcript)

    def _matched_label(
        self,
        matched_segment_id: str | None,
        candidates: list[_ComparableSegment],
    ) -> str | None:
        if not matched_segment_id:
            return None
        for candidate in candidates:
            if candidate.id == matched_segment_id:
                return candidate.label
        return None
