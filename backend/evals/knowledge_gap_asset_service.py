"""
Knowledge Gap → Asset Attachment service.

Powers the "Attach knowledge source" flow: lets a user attach an organization
video or presentation deck to a knowledge gap classified ``resolution_type='other'``
in two of the five categories (missing_knowledge, segment_mismatch).
``unanswered_question`` gaps are resolved via a focused training session
instead — see ``onboarding/services/gap_training_service.py``.

Three public entry points:

* :meth:`rank_suggested_assets` — cheap facet/keyword overlap ranking, no LLM
* :meth:`validate_asset_against_gap` — Claude call with cache (advisory result)
* :meth:`resolve_gap_with_asset` — atomic resolution with row-locking and
  post-commit prompt-snapshot sync routing

Plus :meth:`attach_resolved_by_asset_info` for KG list/detail enrichment so the
"Resolved with: <asset title>" banner can render with no extra round-trips.

Validation never gates resolve — the LLM verdict is advisory. Resolve does
gate on:

* the gap being ``status='active'``, ``resolution_type='other'``, and a category
  in ATTACHABLE_CATEGORIES
* the asset being in the same org and ready (video: status='ready' AND
  segment_count>0; deck: total_slides>0 AND slide_count>0)
* the agent existing and being configured (otherwise ``agent_not_configured``)
* the asset being effectively reachable by the runtime after the resolve
  action (toggle flag + deck active state). If the user declined consent for
  the necessary flips, the resolve is rejected with ``asset_would_be_ignored``
  rather than silently leaving the gap "resolved" with an invisible asset.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Literal, Optional
from uuid import UUID

from anthropic import AsyncAnthropic
from pydantic import BaseModel as PydanticBase, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from db.models.knowledge_gap import (
    KnowledgeGapAssetValidation,
    KnowledgeGapSummary,
)
from db.models.organization_video import OrganizationVideo
from db.models.presentation import PresentationDeck, PresentationSlide
from db.models.sales_agent import SalesAgent
from db.models.sales_agent_prompt_config import SalesAgentPromptConfig
from db.models.video_segment import VideoSegment
from db.repositories.presentation_repository import PresentationRepository
from db.repositories.sales_agent_repository import SalesAgentRepository
from voice_pipeline.services.prompt_review_service import (
    PROMPT_REVIEW_ACTION_NEW,
    PROMPT_REVIEW_DECISION_APPROVE,
    PROMPT_REVIEW_STATUS_PENDING,
    build_review_decision,
    get_prompt_review,
    merge_prompt_review,
)
from voice_pipeline.services.prompt_snapshot_sync import (
    sync_full_prompt_snapshot,
    sync_runtime_prompt_snapshot,
)

logger = logging.getLogger(__name__)


# ── Constants ─────────────────────────────────────────────────────────────

ATTACHABLE_CATEGORIES: frozenset[str] = frozenset(
    {"missing_knowledge", "segment_mismatch"}
)
SEGMENT_MISMATCH_ALLOWED_TYPES: frozenset[str] = frozenset({"video"})
DEFAULT_ALLOWED_TYPES: frozenset[str] = frozenset({"video", "presentation_deck"})

ASSET_TYPE_VIDEO = "video"
ASSET_TYPE_DECK = "presentation_deck"

VERDICT_ADDRESSES = "addresses"
VERDICT_PARTIAL = "partial"
VERDICT_NOT_RELEVANT = "not_relevant"

# Anthropic model — matches the existing knowledge_gap_service consolidation
# pipeline so the cost/quality tradeoff stays consistent across KG features.
_CLAUDE_MODEL = "claude-opus-4-6"
_CLAUDE_MAX_OUTPUT_TOKENS = 1500
_CLAUDE_TIMEOUT_SECONDS = 60.0
_CLAUDE_RETRY_ATTEMPTS = 1  # 1 retry → 2 total attempts
_CLAUDE_RETRY_DELAY_SECONDS = 1.5
_CLAUDE_SYSTEM_PROMPT = (
    "You are a knowledge-base reviewer. You are given the description of a "
    "documented knowledge gap that an AI sales agent has been observed having, "
    "and the contents of a candidate asset (video transcript or presentation "
    "slides). Decide whether the asset's content addresses the gap. Be precise: "
    "cite short snippets from the asset that directly speak to the gap topic. "
    "Return ONLY valid JSON matching the requested schema."
)

_RANKING_LIMIT_MAX = 50
_RANKING_LIMIT_DEFAULT = 10
_VALIDATION_SNIPPETS_MAX = 5
_VALIDATION_SNIPPET_MAX_CHARS = 1000
_VALIDATION_RATIONALE_MAX_CHARS = 500
_VALIDATION_ASSET_CONTENT_CHAR_BUDGET = 24000  # ~6k tokens; bounded prompt size

# Batch validation concurrency caps. Default = 2 so a single batch request
# uses at most 1 (request session) + 2 (isolated per-asset sessions) = 3
# connections, leaving headroom on the 15-connection container pool
# (pool_size=5 + max_overflow=10 in postgres_database.py:86-87). The
# environment variable lets us tune without a deploy if the pool is later
# resized; the hard ceiling protects the rest of the API from misconfig.
_BATCH_VALIDATION_LIMIT_MAX = 20
_BATCH_VALIDATION_CONCURRENCY_DEFAULT = 2
_BATCH_VALIDATION_CONCURRENCY_MAX = 4

# Tokens to ignore in the ranker so common stop words don't dominate the score.
_RANKING_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "a", "an", "and", "or", "but", "if", "so", "to", "of",
        "in", "on", "at", "for", "with", "by", "from", "is", "are",
        "was", "were", "be", "been", "being", "this", "that", "these",
        "those", "it", "its", "as", "we", "you", "they", "i", "our",
        "your", "their", "what", "how", "why", "when", "where", "which",
        "who", "whom", "do", "does", "did", "have", "has", "had", "will",
        "would", "should", "can", "could", "may", "might", "must", "not",
        "no", "yes", "but", "than", "then", "into", "out", "up", "down",
        "over", "under", "again", "further", "more", "most", "less", "least",
    }
)


# ── Errors ────────────────────────────────────────────────────────────────


class KGAssetServiceError(Exception):
    """Base class for service-layer errors. Each subclass maps to an HTTP code
    in the router layer.
    """

    http_status: int = 500
    code: str = "internal_error"

    def __init__(self, message: str, *, body: Optional[dict[str, Any]] = None):
        super().__init__(message)
        self.body = body or {}


class GapNotFoundError(KGAssetServiceError):
    http_status = 404
    code = "summary_not_found"


class AssetNotFoundError(KGAssetServiceError):
    http_status = 404
    code = "asset_not_found"


class CrossOrgError(KGAssetServiceError):
    http_status = 403
    code = "cross_org_forbidden"


class GapNotAttachableError(KGAssetServiceError):
    http_status = 422
    code = "gap_not_attachable"


class InvalidAssetForCategoryError(KGAssetServiceError):
    http_status = 422
    code = "invalid_asset_for_category"


class AssetNotReadyError(KGAssetServiceError):
    http_status = 422
    code = "asset_not_ready"


class AgentNotConfiguredError(KGAssetServiceError):
    http_status = 422
    code = "agent_not_configured"


class AssetWouldBeIgnoredError(KGAssetServiceError):
    http_status = 422
    code = "asset_would_be_ignored"


class GapStateConflictError(KGAssetServiceError):
    """Gap is not active, or an in-flight optimization batch covers it."""

    http_status = 409
    code = "gap_state_conflict"


def _get_batch_concurrency() -> int:
    """Read batch validation concurrency from env, clamped to [1, _MAX].

    Mirrors the existing pattern at batch_eval_service.py:31-39.
    """
    raw = (os.getenv("KG_BATCH_VALIDATE_CONCURRENCY") or "").strip()
    if not raw:
        return _BATCH_VALIDATION_CONCURRENCY_DEFAULT
    try:
        parsed = int(raw)
    except (TypeError, ValueError):
        return _BATCH_VALIDATION_CONCURRENCY_DEFAULT
    return max(1, min(parsed, _BATCH_VALIDATION_CONCURRENCY_MAX))


# ── Pydantic schemas (response shapes) ────────────────────────────────────


class AssetRef(PydanticBase):
    asset_type: Literal["video", "presentation_deck"]
    asset_id: UUID

    model_config = ConfigDict(frozen=True)


class RankedAsset(PydanticBase):
    asset_ref: AssetRef
    title: str
    relevance_score: float = Field(ge=0.0)
    summary: Optional[str] = None
    is_ready: bool


class ValidationSnippet(PydanticBase):
    text: str = Field(max_length=_VALIDATION_SNIPPET_MAX_CHARS)
    source_location: Optional[str] = Field(default=None, max_length=200)


class ToggleState(PydanticBase):
    key: Literal["use_all_videos", "use_active_deck"]
    currently_enabled: bool


class ValidationResult(PydanticBase):
    """Returned by ``validate_asset_against_gap``. Always carries preflight
    metadata (``required_toggle``, ``deck_activation_needed``) regardless of
    LLM outcome so the frontend confirmation step can render in either path.
    """

    status: Literal["completed", "unavailable"]
    verdict: Optional[Literal["addresses", "partial", "not_relevant"]] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    snippets: list[ValidationSnippet] = Field(default_factory=list)
    rationale: str = Field(default="", max_length=_VALIDATION_RATIONALE_MAX_CHARS)
    cached: bool
    asset_ref: AssetRef
    required_toggle: ToggleState
    deck_activation_needed: bool


class _ClaudeStructuredOutput(PydanticBase):
    """Schema enforced on the Claude validation response.

    Used as the strict return contract and as the JSON-schema sample shown
    to Claude in the prompt. Parsing of Claude's reply uses the lenient
    :class:`_RawClaudeOutput` below; over-length text is truncated in code
    before being repackaged into this strict shape.
    """

    verdict: Literal["addresses", "partial", "not_relevant"]
    confidence: float = Field(ge=0.0, le=1.0)
    snippets: list[ValidationSnippet] = Field(default_factory=list)
    rationale: str = Field(default="", max_length=_VALIDATION_RATIONALE_MAX_CHARS)


class _RawClaudeSnippet(PydanticBase):
    """Lenient parsing shape for snippets — length normalization in code."""

    text: str = ""
    source_location: Optional[str] = None


class _RawClaudeOutput(PydanticBase):
    """Lenient parsing shape for Claude's JSON response.

    Drops ``max_length`` from text fields so a Claude overshoot (longer
    snippet / rationale than the prompt asked for) gets gracefully
    truncated rather than rejected → retried → ``status='unavailable'``.
    Structural constraints stay strict: ``verdict`` literal, ``confidence``
    range, field presence — those still trigger retry on mismatch.
    """

    verdict: Literal["addresses", "partial", "not_relevant"]
    confidence: float = Field(ge=0.0, le=1.0)
    snippets: list[_RawClaudeSnippet] = Field(default_factory=list)
    rationale: str = ""


# ── Internal data structures ──────────────────────────────────────────────


@dataclass(frozen=True)
class _ResolveOutcome:
    summary: KnowledgeGapSummary
    toggle_was_flipped: bool
    deck_was_activated: bool


# ── Service ───────────────────────────────────────────────────────────────


class KnowledgeGapAssetService:
    """Service powering the "Attach knowledge source" flow.

    Construct per-request with the active SQLAlchemy session. State helpers
    (Anthropic client) are lazy + cached on the instance.
    """

    def __init__(self, session: AsyncSession):
        self.session = session
        self._anthropic_client: Optional[AsyncAnthropic] = None

    # ── Anthropic client (lazy) ──────────────────────────────────────────

    def _get_anthropic_client(self) -> AsyncAnthropic:
        if self._anthropic_client is not None:
            return self._anthropic_client
        api_key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured")
        self._anthropic_client = AsyncAnthropic(api_key=api_key)
        return self._anthropic_client

    @staticmethod
    def _extract_anthropic_text(response: Any) -> str:
        content_blocks = getattr(response, "content", None) or []
        parts = [
            str(block.text)
            for block in content_blocks
            if getattr(block, "type", None) == "text" and getattr(block, "text", None)
        ]
        return "".join(parts).strip()

    @staticmethod
    def _strip_json_fences(raw_text: str) -> str:
        cleaned = raw_text.strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned[len("```json"):]
        elif cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        return cleaned.strip()

    # ── Helpers (typing + readiness) ──────────────────────────────────────

    @staticmethod
    def get_required_toggle_key(asset_type: str) -> Literal["use_all_videos", "use_active_deck"]:
        if asset_type == ASSET_TYPE_VIDEO:
            return "use_all_videos"
        if asset_type == ASSET_TYPE_DECK:
            return "use_active_deck"
        raise ValueError(f"Unknown asset_type {asset_type!r}")

    @staticmethod
    def _allowed_asset_types_for_category(category: str) -> frozenset[str]:
        if category == "segment_mismatch":
            return SEGMENT_MISMATCH_ALLOWED_TYPES
        return DEFAULT_ALLOWED_TYPES

    async def _video_segment_count(self, video_id: UUID) -> int:
        result = await self.session.execute(
            select(func.count(VideoSegment.id)).where(
                VideoSegment.organization_video_id == video_id
            )
        )
        return int(result.scalar() or 0)

    async def _video_max_segment_updated_at(
        self, video_id: UUID
    ) -> Optional[datetime]:
        result = await self.session.execute(
            select(func.max(VideoSegment.updated_at)).where(
                VideoSegment.organization_video_id == video_id
            )
        )
        return result.scalar()

    async def _deck_slide_count(self, deck_id: UUID) -> int:
        result = await self.session.execute(
            select(func.count(PresentationSlide.id)).where(
                PresentationSlide.deck_id == deck_id
            )
        )
        return int(result.scalar() or 0)

    async def _is_video_ready(
        self, video: OrganizationVideo
    ) -> tuple[bool, dict[str, Any]]:
        """Return (ready, readiness_meta).

        Video readiness requires status='ready' AND at least one segment, since
        the runtime only consumes the segment catalog
        (``runtime.py::_build_runtime_segment_catalog_section``). A status='ready'
        video with zero segments contributes nothing to the agent prompt.
        """
        segment_count = await self._video_segment_count(video.id)
        meta = {
            "current_status": video.status,
            "segment_count": segment_count,
        }
        return (video.status == "ready" and segment_count > 0), meta

    async def _is_deck_ready(
        self, deck: PresentationDeck
    ) -> tuple[bool, dict[str, Any]]:
        slide_count = await self._deck_slide_count(deck.id)
        total = int(deck.total_slides or 0)
        meta = {
            "total_slides": total,
            "slide_count": slide_count,
        }
        return (total > 0 and slide_count > 0), meta

    async def _compute_asset_version(
        self,
        asset_type: str,
        asset: Any,
    ) -> dict[str, Any]:
        """JSONB-friendly version snapshot used as the cache invalidation key."""
        if asset_type == ASSET_TYPE_VIDEO:
            segment_count = await self._video_segment_count(asset.id)
            max_seg_updated = await self._video_max_segment_updated_at(asset.id)
            return {
                "updated_at": _iso(asset.updated_at),
                "status": asset.status,
                "segment_count": segment_count,
                "max_segment_updated_at": _iso(max_seg_updated),
            }
        if asset_type == ASSET_TYPE_DECK:
            slide_count = await self._deck_slide_count(asset.id)
            return {
                "updated_at": _iso(asset.updated_at),
                "total_slides": int(asset.total_slides or 0),
                "slide_count": slide_count,
            }
        raise ValueError(f"Unknown asset_type {asset_type!r}")

    # ── Loaders (with org guard) ──────────────────────────────────────────

    async def _load_summary_for_org(
        self, summary_id: UUID, org_id: UUID
    ) -> KnowledgeGapSummary:
        result = await self.session.execute(
            select(KnowledgeGapSummary).where(
                KnowledgeGapSummary.id == summary_id,
                KnowledgeGapSummary.organization_id == org_id,
            )
        )
        summary = result.scalar_one_or_none()
        if summary is None:
            raise GapNotFoundError(f"Knowledge gap summary {summary_id} not found")
        return summary

    async def _load_summary_for_org_locked(
        self, summary_id: UUID, org_id: UUID
    ) -> KnowledgeGapSummary:
        """Same as :meth:`_load_summary_for_org` but with SELECT FOR UPDATE.

        Mirrors the prompt-update path's row-lock so concurrent resolve
        attempts on the same gap are serialised.
        """
        result = await self.session.execute(
            select(KnowledgeGapSummary)
            .where(
                KnowledgeGapSummary.id == summary_id,
                KnowledgeGapSummary.organization_id == org_id,
            )
            .with_for_update()
        )
        summary = result.scalar_one_or_none()
        if summary is None:
            raise GapNotFoundError(f"Knowledge gap summary {summary_id} not found")
        return summary

    async def _load_video_for_org(
        self, video_id: UUID, org_id: UUID
    ) -> OrganizationVideo:
        result = await self.session.execute(
            select(OrganizationVideo).where(OrganizationVideo.id == video_id)
        )
        video = result.scalar_one_or_none()
        if video is None:
            raise AssetNotFoundError(f"Video {video_id} not found")
        if video.organization_id != org_id:
            raise CrossOrgError(
                f"Video {video_id} does not belong to organization {org_id}"
            )
        return video

    async def _load_deck_for_org(
        self, deck_id: UUID, org_id: UUID
    ) -> PresentationDeck:
        result = await self.session.execute(
            select(PresentationDeck).where(PresentationDeck.id == deck_id)
        )
        deck = result.scalar_one_or_none()
        if deck is None:
            raise AssetNotFoundError(f"Presentation deck {deck_id} not found")
        if deck.organization_id != org_id:
            raise CrossOrgError(
                f"Deck {deck_id} does not belong to organization {org_id}"
            )
        return deck

    async def _load_asset_for_org(
        self, asset_ref: AssetRef, org_id: UUID
    ) -> Any:
        if asset_ref.asset_type == ASSET_TYPE_VIDEO:
            return await self._load_video_for_org(asset_ref.asset_id, org_id)
        if asset_ref.asset_type == ASSET_TYPE_DECK:
            return await self._load_deck_for_org(asset_ref.asset_id, org_id)
        raise ValueError(f"Unknown asset_type {asset_ref.asset_type!r}")

    async def _load_agent_and_config(
        self, org_id: UUID
    ) -> tuple[SalesAgent, SalesAgentPromptConfig]:
        repo = SalesAgentRepository(self.session)
        agent = await repo.get_by_organization_id(org_id)
        if agent is None or not agent.is_active:
            raise AgentNotConfiguredError(
                f"No active sales agent configured for organization {org_id}"
            )
        config = agent.prompt_config
        if config is None:
            raise AgentNotConfiguredError(
                f"Sales agent for organization {org_id} has no prompt configuration"
            )
        return agent, config

    # ── Validation: gap-state guards used by both validate + resolve ─────

    @staticmethod
    def _assert_gap_attachable(summary: KnowledgeGapSummary) -> None:
        if summary.resolution_type not in {"other", "product_capture"}:
            raise GapNotAttachableError(
                f"Summary resolution_type={summary.resolution_type or 'null'!r} "
                "is not attachable",
            )
        if summary.category not in ATTACHABLE_CATEGORIES:
            raise GapNotAttachableError(
                f"Summary category={summary.category!r} is not in the attachable set",
            )

    @staticmethod
    def _assert_asset_type_for_category(
        asset_type: str, category: str
    ) -> None:
        allowed = (
            SEGMENT_MISMATCH_ALLOWED_TYPES
            if category == "segment_mismatch"
            else DEFAULT_ALLOWED_TYPES
        )
        if asset_type not in allowed:
            raise InvalidAssetForCategoryError(
                f"asset_type={asset_type!r} is not allowed for category={category!r}",
            )

    async def _assert_asset_ready(
        self, asset_type: str, asset: Any
    ) -> None:
        if asset_type == ASSET_TYPE_VIDEO:
            ready, meta = await self._is_video_ready(asset)
        else:
            ready, meta = await self._is_deck_ready(asset)
        if not ready:
            raise AssetNotReadyError(
                f"Asset {asset.id} is not ready for use",
                body={"asset_type": asset_type, **meta},
            )

    # ── Public: rank suggested assets (no LLM) ───────────────────────────

    async def rank_suggested_assets(
        self,
        summary_id: UUID,
        org_id: UUID,
        limit: int = _RANKING_LIMIT_DEFAULT,
    ) -> list[RankedAsset]:
        """Return up to ``limit`` org-scoped assets ranked by cheap text overlap.

        Filters to ready assets only (videos with segments, decks with slides),
        skips disallowed asset types based on category (segment_mismatch =>
        videos only). No Claude call — purely token overlap weighted by
        inverse-document-frequency over the candidate set.
        """
        summary = await self._load_summary_for_org(summary_id, org_id)
        self._assert_gap_attachable(summary)

        clamped_limit = max(1, min(limit, _RANKING_LIMIT_MAX))
        allowed_types = self._allowed_asset_types_for_category(summary.category)
        gap_tokens = _tokenize(_compose_gap_text(summary))

        candidates: list[tuple[AssetRef, str, Optional[str], list[str], bool]] = []

        if ASSET_TYPE_VIDEO in allowed_types:
            video_rows = (
                await self.session.execute(
                    select(OrganizationVideo)
                    .where(
                        OrganizationVideo.organization_id == org_id,
                        OrganizationVideo.status == "ready",
                    )
                    .options(selectinload(OrganizationVideo.segments))
                )
            ).scalars().all()
            for video in video_rows:
                segments = list(video.segments or [])
                if not segments:
                    continue
                tokens = _tokenize(_compose_video_text(video, segments))
                candidates.append(
                    (
                        AssetRef(asset_type=ASSET_TYPE_VIDEO, asset_id=video.id),
                        video.title or video.original_filename or str(video.id),
                        video.description,
                        tokens,
                        True,
                    )
                )

        if ASSET_TYPE_DECK in allowed_types:
            deck_rows = (
                await self.session.execute(
                    select(PresentationDeck)
                    .where(
                        PresentationDeck.organization_id == org_id,
                        PresentationDeck.total_slides > 0,
                    )
                    .options(selectinload(PresentationDeck.slides))
                )
            ).scalars().all()
            for deck in deck_rows:
                slides = list(deck.slides or [])
                if not slides:
                    continue
                tokens = _tokenize(_compose_deck_text(deck, slides))
                candidates.append(
                    (
                        AssetRef(asset_type=ASSET_TYPE_DECK, asset_id=deck.id),
                        deck.title or deck.filename or str(deck.id),
                        deck.description,
                        tokens,
                        True,
                    )
                )

        if not candidates:
            return []

        idf = _compute_idf([tokens for (_, _, _, tokens, _) in candidates])

        scored: list[tuple[float, AssetRef, str, Optional[str], bool]] = []
        for asset_ref, title, summary_text, tokens, is_ready in candidates:
            score = _relevance_score(gap_tokens, tokens, idf)
            scored.append((score, asset_ref, title, summary_text, is_ready))

        scored.sort(key=lambda row: row[0], reverse=True)

        return [
            RankedAsset(
                asset_ref=asset_ref,
                title=title,
                relevance_score=round(float(score), 4),
                summary=summary_text,
                is_ready=is_ready,
            )
            for (score, asset_ref, title, summary_text, is_ready) in scored[:clamped_limit]
        ]

    # ── Public: validate asset against gap (advisory, with cache) ────────

    async def validate_asset_against_gap(
        self,
        summary_id: UUID,
        asset_ref: AssetRef,
        user_id: Optional[UUID],
        org_id: UUID,
    ) -> ValidationResult:
        """Run (or reuse cached) LLM validation of the asset against the gap.

        Always returns a 200-shaped ``ValidationResult``. ``status='unavailable'``
        is used when the LLM call fails or returns malformed output — in that
        case the cache is NOT written, so the next attempt re-tries Claude
        rather than locking in a bogus negative verdict.
        """
        summary = await self._load_summary_for_org(summary_id, org_id)
        self._assert_gap_attachable(summary)
        self._assert_asset_type_for_category(asset_ref.asset_type, summary.category)
        asset = await self._load_asset_for_org(asset_ref, org_id)
        await self._assert_asset_ready(asset_ref.asset_type, asset)

        # Preflight metadata is computed regardless of cache hit / LLM outcome.
        agent, config = await self._load_agent_and_config(org_id)
        toggle_key = self.get_required_toggle_key(asset_ref.asset_type)
        toggle_state = ToggleState(
            key=toggle_key,
            currently_enabled=bool(getattr(config, toggle_key, False)),
        )
        deck_activation_needed = (
            asset_ref.asset_type == ASSET_TYPE_DECK
            and not bool(getattr(asset, "is_active", False))
        )

        current_version = await self._compute_asset_version(asset_ref.asset_type, asset)

        # Cache lookup
        cached_row = await self._load_cached_validation(summary_id, asset_ref)
        if cached_row is not None and cached_row.asset_version_snapshot == current_version:
            return ValidationResult(
                status="completed",
                verdict=cached_row.verdict,
                confidence=cached_row.confidence,
                snippets=[
                    ValidationSnippet(**s)
                    for s in (cached_row.snippets or [])
                    if isinstance(s, dict)
                ],
                rationale=cached_row.rationale or "",
                cached=True,
                asset_ref=asset_ref,
                required_toggle=toggle_state,
                deck_activation_needed=deck_activation_needed,
            )

        # Cache miss — invoke Claude. Failures fall through to status='unavailable'.
        llm_output = await self._call_claude_validation(summary, asset_ref, asset)

        if llm_output is None:
            return ValidationResult(
                status="unavailable",
                verdict=None,
                confidence=None,
                snippets=[],
                rationale="",
                cached=False,
                asset_ref=asset_ref,
                required_toggle=toggle_state,
                deck_activation_needed=deck_activation_needed,
            )

        # Persist the successful validation. Atomic UPSERT against the partial
        # unique indexes — concurrent validators for the same (summary, asset)
        # converge on a single row instead of racing into an IntegrityError.
        await self._upsert_validation_cache(
            summary=summary,
            asset_ref=asset_ref,
            asset_version_snapshot=current_version,
            llm_output=llm_output,
            user_id=user_id,
        )
        await self.session.commit()

        return ValidationResult(
            status="completed",
            verdict=llm_output.verdict,
            confidence=llm_output.confidence,
            snippets=llm_output.snippets,
            rationale=llm_output.rationale,
            cached=False,
            asset_ref=asset_ref,
            required_toggle=toggle_state,
            deck_activation_needed=deck_activation_needed,
        )

    # ── Public: batch validate (concurrent, isolated sessions) ───────────

    async def batch_validate_assets_against_gap(
        self,
        summary_id: UUID,
        asset_refs: list[AssetRef],
        user_id: Optional[UUID],
        org_id: UUID,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        concurrency: Optional[int] = None,
    ) -> list[
        tuple[AssetRef, Optional[ValidationResult], Optional[KGAssetServiceError]]
    ]:
        """Validate N assets against a gap concurrently with isolated sessions.

        The summary-level guards (load + assert_gap_attachable) run once on
        ``self.session`` before fan-out so we fail fast on a missing /
        non-attachable gap. Per-asset validation then runs in independent
        sessions from ``session_factory`` — each call's commit-on-cache-write
        path (line 726) is therefore isolated, with no cross-row transaction
        interaction.

        Per-row exceptions are caught and returned as the third tuple element
        (``KGAssetServiceError`` or None). The batch never raises for individual
        asset failures — only for top-level gap guard failures, which surface
        as ``KGAssetServiceError`` from the outer ``_load_summary_for_org`` /
        ``_assert_gap_attachable`` calls.

        ``concurrency`` defaults to the env-tunable
        :func:`_get_batch_concurrency` value. The cap protects the shared
        connection pool — see comment on
        :data:`_BATCH_VALIDATION_CONCURRENCY_DEFAULT`.
        """
        if not asset_refs:
            return []
        if len(asset_refs) > _BATCH_VALIDATION_LIMIT_MAX:
            # Hard guard mirroring the router-level Pydantic constraint so
            # direct callers (tests, scripts) hit the same ceiling.
            raise ValueError(
                f"asset_refs length {len(asset_refs)} exceeds "
                f"max {_BATCH_VALIDATION_LIMIT_MAX}"
            )

        # Top-level guards (raise on failure — the batch as a whole is invalid).
        summary = await self._load_summary_for_org(summary_id, org_id)
        self._assert_gap_attachable(summary)

        effective = (
            concurrency if concurrency is not None else _get_batch_concurrency()
        )
        sem = asyncio.Semaphore(max(1, effective))

        async def _validate_one(
            asset_ref: AssetRef,
        ) -> tuple[AssetRef, Optional[ValidationResult], Optional[KGAssetServiceError]]:
            async with sem:
                try:
                    async with session_factory() as fresh_session:
                        inner = KnowledgeGapAssetService(fresh_session)
                        result = await inner.validate_asset_against_gap(
                            summary_id=summary_id,
                            asset_ref=asset_ref,
                            user_id=user_id,
                            org_id=org_id,
                        )
                    return asset_ref, result, None
                except KGAssetServiceError as exc:
                    return asset_ref, None, exc
                except Exception as exc:
                    logger.exception(
                        "Unexpected per-row validate failure summary=%s asset=%s",
                        summary_id, asset_ref.asset_id,
                    )
                    wrapped = KGAssetServiceError(
                        str(exc) or "internal_error"
                    )
                    return asset_ref, None, wrapped

        return await asyncio.gather(
            *[_validate_one(r) for r in asset_refs]
        )

    async def _load_cached_validation(
        self, summary_id: UUID, asset_ref: AssetRef
    ) -> Optional[KnowledgeGapAssetValidation]:
        if asset_ref.asset_type == ASSET_TYPE_VIDEO:
            stmt = select(KnowledgeGapAssetValidation).where(
                KnowledgeGapAssetValidation.summary_id == summary_id,
                KnowledgeGapAssetValidation.asset_type == ASSET_TYPE_VIDEO,
                KnowledgeGapAssetValidation.organization_video_id == asset_ref.asset_id,
            )
        else:
            stmt = select(KnowledgeGapAssetValidation).where(
                KnowledgeGapAssetValidation.summary_id == summary_id,
                KnowledgeGapAssetValidation.asset_type == ASSET_TYPE_DECK,
                KnowledgeGapAssetValidation.presentation_deck_id == asset_ref.asset_id,
            )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def _upsert_validation_cache(
        self,
        *,
        summary: KnowledgeGapSummary,
        asset_ref: AssetRef,
        asset_version_snapshot: dict[str, Any],
        llm_output: _ClaudeStructuredOutput,
        user_id: Optional[UUID],
    ) -> None:
        """Atomic UPSERT against the partial unique index for the asset type.

        Targets ``uq_kgav_summary_video`` or ``uq_kgav_summary_deck`` from
        ``20260501000001_create_kg_asset_validations.sql``. Two concurrent
        validators for the same ``(summary, asset)`` pair both land here with
        ``existing_row=None`` after their independent cache lookups; the
        ``ON CONFLICT DO UPDATE`` clause makes the second writer overwrite
        the first instead of raising ``IntegrityError`` (which would surface
        as a 500 on the single-asset path or as a leaked Postgres error on
        the batch path).
        """
        snippet_payload = [s.model_dump() for s in llm_output.snippets[:_VALIDATION_SNIPPETS_MAX]]
        now = datetime.now(timezone.utc)

        is_video = asset_ref.asset_type == ASSET_TYPE_VIDEO
        values = {
            "organization_id": summary.organization_id,
            "summary_id": summary.id,
            "asset_type": asset_ref.asset_type,
            "organization_video_id": asset_ref.asset_id if is_video else None,
            "presentation_deck_id": None if is_video else asset_ref.asset_id,
            "verdict": llm_output.verdict,
            "confidence": llm_output.confidence,
            "snippets": snippet_payload,
            "rationale": llm_output.rationale or "",
            "asset_version_snapshot": asset_version_snapshot,
            "validated_by_user_id": user_id,
            "validated_at": now,
        }

        # On conflict, refresh everything except the immutable join keys
        # (organization_id, summary_id, asset_type, the FK column) and
        # created_at. This matches the pre-UPSERT in-place mutation branch.
        update_set = {
            "verdict": llm_output.verdict,
            "confidence": llm_output.confidence,
            "snippets": snippet_payload,
            "rationale": llm_output.rationale or "",
            "asset_version_snapshot": asset_version_snapshot,
            "validated_by_user_id": user_id,
            "validated_at": now,
        }

        if is_video:
            index_elements = [
                KnowledgeGapAssetValidation.summary_id,
                KnowledgeGapAssetValidation.organization_video_id,
            ]
            index_where = KnowledgeGapAssetValidation.organization_video_id.isnot(None)
        else:
            index_elements = [
                KnowledgeGapAssetValidation.summary_id,
                KnowledgeGapAssetValidation.presentation_deck_id,
            ]
            index_where = KnowledgeGapAssetValidation.presentation_deck_id.isnot(None)

        stmt = (
            pg_insert(KnowledgeGapAssetValidation)
            .values(**values)
            .on_conflict_do_update(
                index_elements=index_elements,
                index_where=index_where,
                set_=update_set,
            )
        )
        await self.session.execute(stmt)

    async def _call_claude_validation(
        self,
        summary: KnowledgeGapSummary,
        asset_ref: AssetRef,
        asset: Any,
    ) -> Optional[_ClaudeStructuredOutput]:
        """Invoke Claude with timeout + 1 retry. Return None on any failure
        path so the caller can short-circuit to ``status='unavailable'``.
        """
        try:
            client = self._get_anthropic_client()
        except RuntimeError as exc:
            logger.warning("Anthropic client unavailable for validation: %s", exc)
            return None

        try:
            asset_text = await self._render_asset_text(asset_ref.asset_type, asset)
        except Exception:
            logger.exception(
                "Failed to render asset text for validation summary=%s asset=%s",
                summary.id,
                asset_ref.asset_id,
            )
            return None

        gap_text = _compose_gap_text(summary)
        schema_json = json.dumps(_ClaudeStructuredOutput.model_json_schema(), indent=2)
        user_prompt = (
            "Knowledge gap to evaluate:\n"
            f"<gap>\n{gap_text}\n</gap>\n\n"
            "Candidate asset content:\n"
            f"<asset asset_type=\"{asset_ref.asset_type}\">\n"
            f"{asset_text}\n"
            "</asset>\n\n"
            "Decide whether the asset's content addresses the gap. If it does, cite up to "
            f"{_VALIDATION_SNIPPETS_MAX} short snippets from the asset (max "
            f"{_VALIDATION_SNIPPET_MAX_CHARS} characters each) that directly speak to the gap. "
            "Set 'verdict' to one of: 'addresses' (asset clearly addresses the gap), 'partial' "
            "(asset is related but does not fully resolve the gap), 'not_relevant' (asset is unrelated). "
            "Set 'confidence' between 0.0 and 1.0. Keep 'rationale' under "
            f"{_VALIDATION_RATIONALE_MAX_CHARS} characters.\n\n"
            "Return ONLY valid JSON matching this schema:\n"
            f"<json_schema>\n{schema_json}\n</json_schema>\n"
        )

        attempts = _CLAUDE_RETRY_ATTEMPTS + 1
        last_exc: Optional[Exception] = None
        for attempt in range(attempts):
            try:
                async with client.messages.stream(
                    model=_CLAUDE_MODEL,
                    max_tokens=_CLAUDE_MAX_OUTPUT_TOKENS,
                    system=_CLAUDE_SYSTEM_PROMPT,
                    messages=[{"role": "user", "content": user_prompt}],
                ) as stream:
                    response = await asyncio.wait_for(
                        stream.get_final_message(),
                        timeout=_CLAUDE_TIMEOUT_SECONDS,
                    )
                if getattr(response, "stop_reason", None) == "max_tokens":
                    logger.warning(
                        "KG asset validation truncated (max_tokens) on attempt %s", attempt + 1
                    )
                    last_exc = RuntimeError("Claude response truncated at max_tokens")
                    if attempt < attempts - 1:
                        await asyncio.sleep(_CLAUDE_RETRY_DELAY_SECONDS)
                        continue
                    return None
                raw_text = self._extract_anthropic_text(response)
                if not raw_text:
                    last_exc = RuntimeError("Empty Claude response")
                    if attempt < attempts - 1:
                        await asyncio.sleep(_CLAUDE_RETRY_DELAY_SECONDS)
                        continue
                    return None
                # Parse with the lenient schema so a Claude overshoot on
                # snippet text / rationale length doesn't reject the whole
                # response. Truncation below repackages into the strict
                # _ClaudeStructuredOutput / ValidationSnippet shapes, which
                # re-validate bounds at construction time.
                parsed = _RawClaudeOutput.model_validate(
                    json.loads(self._strip_json_fences(raw_text))
                )
                trimmed_snippets = [
                    ValidationSnippet(
                        text=(s.text or "")[:_VALIDATION_SNIPPET_MAX_CHARS],
                        source_location=(
                            s.source_location[:200]
                            if s.source_location is not None
                            else None
                        ),
                    )
                    for s in parsed.snippets[:_VALIDATION_SNIPPETS_MAX]
                ]
                return _ClaudeStructuredOutput(
                    verdict=parsed.verdict,
                    confidence=max(0.0, min(1.0, float(parsed.confidence))),
                    snippets=trimmed_snippets,
                    rationale=(parsed.rationale or "")[:_VALIDATION_RATIONALE_MAX_CHARS],
                )
            except (asyncio.TimeoutError, ValidationError, json.JSONDecodeError, RuntimeError) as exc:
                last_exc = exc
                logger.warning(
                    "KG asset validation transient failure on attempt %s: %s",
                    attempt + 1,
                    exc,
                )
                if attempt < attempts - 1:
                    await asyncio.sleep(_CLAUDE_RETRY_DELAY_SECONDS)
                    continue
                return None
            except Exception as exc:  # pragma: no cover — unexpected SDK failure path
                logger.exception(
                    "Unexpected error during KG asset validation: %s", exc
                )
                return None

        logger.warning(
            "KG asset validation exhausted retries: %s", last_exc
        )
        return None

    async def _render_asset_text(self, asset_type: str, asset: Any) -> str:
        """Render bounded asset content for the LLM prompt.

        Query child rows explicitly. Accessing async ORM relationships here can
        trigger lazy IO outside SQLAlchemy's greenlet context and raise
        MissingGreenlet.
        """
        if asset_type == ASSET_TYPE_VIDEO:
            seg_result = await self.session.execute(
                select(VideoSegment)
                .where(VideoSegment.organization_video_id == asset.id)
                .order_by(VideoSegment.segment_order.asc())
            )
            segments = list(seg_result.scalars().all())
            return _render_video_for_prompt(asset, segments)

        if asset_type == ASSET_TYPE_DECK:
            slide_result = await self.session.execute(
                select(PresentationSlide)
                .where(PresentationSlide.deck_id == asset.id)
                .order_by(PresentationSlide.slide_number.asc())
            )
            slides = list(slide_result.scalars().all())
            return _render_deck_for_prompt(asset, slides)

        raise ValueError(f"Unknown asset_type {asset_type!r}")

    # ── Public: resolve gap with asset (atomic) ──────────────────────────

    async def resolve_gap_with_asset(
        self,
        summary_id: UUID,
        asset_ref: AssetRef,
        user_id: Optional[UUID],
        org_id: UUID,
        *,
        enable_toggle: bool,
        activate_deck: bool,
    ) -> KnowledgeGapSummary:
        """Atomically resolve a gap by attaching the given asset.

        Steps (within one DB transaction):

        1. ``SELECT FOR UPDATE`` on the summary
        2. validate state (active, attachable, asset for category, ready)
        3. validate no in-flight optimization batch references this summary
        4. validate ``effectively_usable`` (toggle / deck active state)
        5. flip toggle if requested + needed
        6. activate deck if requested + needed
        7. mark summary resolved with attribution columns

        After commit, dispatch the appropriate prompt-snapshot sync path.
        Sync failures are logged but do not roll back the resolve.

        Returns the refreshed summary.
        """
        outcome = await self._apply_asset_resolution(
            summary_id=summary_id,
            asset_ref=asset_ref,
            user_id=user_id,
            org_id=org_id,
            enable_toggle=enable_toggle,
            activate_deck=activate_deck,
        )

        # Post-commit sync routing. Both helpers reload state internally and
        # are best-effort — they never raise. This conditional routing is
        # specific to the existing "Attach knowledge source" surface; the
        # product-capture path lives in knowledge_gap_capture_service and
        # owns its own (unconditional full-sync) routing.
        if outcome.toggle_was_flipped:
            # Full sync covers prompt-config + runtime sections.
            await sync_full_prompt_snapshot(org_id, user_id)
        elif outcome.deck_was_activated:
            # Runtime catalog changed but prompt-config fields did not.
            await sync_runtime_prompt_snapshot(org_id)

        return outcome.summary

    async def _apply_asset_resolution(
        self,
        *,
        summary_id: UUID,
        asset_ref: AssetRef,
        user_id: Optional[UUID],
        org_id: UUID,
        enable_toggle: bool,
        activate_deck: bool,
        segment_ids_to_approve: Optional[Iterable[UUID]] = None,
        require_attachable: bool = True,
        allowed_statuses: tuple[str, ...] = ("active",),
    ) -> _ResolveOutcome:
        """Lock the summary, apply attribution + toggle/deck + segment approvals,
        commit. Returns the outcome dataclass; sync routing lives at the public
        caller.

        Default kwargs (``segment_ids_to_approve=None``, ``require_attachable=True``,
        ``allowed_statuses=("active",)``) preserve byte-identical behavior of the
        existing :meth:`resolve_gap_with_asset` public method. The new
        product-capture resolver passes ``require_attachable=False``,
        ``allowed_statuses=("resolving_via_product_capture",)``, and a list of
        segment IDs to approve atomically with the resolve.
        """
        summary = await self._load_summary_for_org_locked(summary_id, org_id)
        if require_attachable:
            self._assert_gap_attachable(summary)

        if summary.status == "resolving_via_prompt":
            raise GapStateConflictError(
                "A prompt-update optimization run is already in progress for this summary",
            )
        if summary.status not in allowed_statuses:
            raise GapStateConflictError(
                f"Summary is not in an applicable state (status={summary.status})",
            )

        self._assert_asset_type_for_category(asset_ref.asset_type, summary.category)
        asset = await self._load_asset_for_org(asset_ref, org_id)
        await self._assert_asset_ready(asset_ref.asset_type, asset)

        # No in-flight optimization batch covering this summary (mirrors the
        # prompt-update path's guard at knowledge_gap_router.py:876-889).
        await self._assert_no_inflight_optimization_batch(org_id, summary.id)

        # Agent + config (raises agent_not_configured if missing).
        agent, config = await self._load_agent_and_config(org_id)

        toggle_key = self.get_required_toggle_key(asset_ref.asset_type)
        toggle_currently_enabled = bool(getattr(config, toggle_key, False))
        deck = asset if asset_ref.asset_type == ASSET_TYPE_DECK else None
        deck_currently_active = bool(getattr(deck, "is_active", True)) if deck else True

        # Effectively-usable check — if the user declined consent for the
        # required state changes, refuse to mark resolved.
        if asset_ref.asset_type == ASSET_TYPE_VIDEO:
            effectively_usable = toggle_currently_enabled or enable_toggle
        else:
            effectively_usable = (
                (toggle_currently_enabled or enable_toggle)
                and (deck_currently_active or activate_deck)
            )
        if not effectively_usable:
            missing: list[str] = []
            if not (toggle_currently_enabled or enable_toggle):
                missing.append("enable_toggle")
            if (
                asset_ref.asset_type == ASSET_TYPE_DECK
                and not (deck_currently_active or activate_deck)
            ):
                missing.append("activate_deck")
            raise AssetWouldBeIgnoredError(
                "Resolving with this asset would leave it invisible to the agent",
                body={
                    "asset_type": asset_ref.asset_type,
                    "required_toggle": {
                        "key": toggle_key,
                        "currently_enabled": toggle_currently_enabled,
                    },
                    "deck_activation_needed": (
                        asset_ref.asset_type == ASSET_TYPE_DECK
                        and not deck_currently_active
                    ),
                    "missing_consent": missing,
                },
            )

        # Apply the toggle flip + deck activation if requested + needed.
        toggle_was_flipped = False
        if enable_toggle and not toggle_currently_enabled:
            setattr(config, toggle_key, True)
            toggle_was_flipped = True

        deck_was_activated = False
        if (
            asset_ref.asset_type == ASSET_TYPE_DECK
            and activate_deck
            and not deck_currently_active
        ):
            presentation_repo = PresentationRepository(self.session)
            updated = await presentation_repo.activate_deck(
                deck_id=deck.id,
                organization_id=org_id,
            )
            if updated is None:
                # The deck disappeared between the load and activate; treat
                # as a not-found rather than silently succeeding.
                raise AssetNotFoundError(
                    f"Presentation deck {deck.id} could not be activated"
                )
            deck_was_activated = True

        # Mark resolved with attribution.
        now = datetime.now(timezone.utc)
        summary.status = "resolved"
        summary.resolved_at = now
        summary.resolved_by_user_id = user_id
        if asset_ref.asset_type == ASSET_TYPE_VIDEO:
            summary.resolved_by_organization_video_id = asset_ref.asset_id
            summary.resolved_by_presentation_deck_id = None
        else:
            summary.resolved_by_presentation_deck_id = asset_ref.asset_id
            summary.resolved_by_organization_video_id = None
        # Clear any stale prompt-update outcome banner since the gap is now
        # resolved by a different mechanism.
        summary.last_prompt_update_outcome = None

        # Segment approval — only product-capture passes a non-None list.
        # Stamps ``custom_metadata.prompt_review.status='prompt_approved'`` via
        # the canonical helpers so the segments enter the prompt-facing
        # catalog atomically with the resolve. Unknown segment IDs are
        # silently skipped (defensive; the caller already constrained the IDs
        # to those belonging to the captured video).
        if segment_ids_to_approve:
            approve_ids = [UUID(str(sid)) for sid in segment_ids_to_approve]
            if approve_ids:
                seg_result = await self.session.execute(
                    select(VideoSegment).where(VideoSegment.id.in_(approve_ids))
                )
                segments_to_update = list(seg_result.scalars().all())
                reviewer_id = str(user_id) if user_id is not None else ""
                for segment in segments_to_update:
                    current_metadata = segment.custom_metadata or {}
                    current_review = get_prompt_review(current_metadata)
                    if not current_review:
                        current_review = {
                            "status": PROMPT_REVIEW_STATUS_PENDING,
                            "recommended_action": PROMPT_REVIEW_ACTION_NEW,
                        }
                    updated_review = build_review_decision(
                        current_review,
                        decision=PROMPT_REVIEW_DECISION_APPROVE,
                        reviewer_id=reviewer_id,
                    )
                    # Reassigning the whole dict triggers SQLAlchemy change
                    # detection on the JSONB column — no flag_modified needed.
                    segment.custom_metadata = merge_prompt_review(
                        current_metadata, updated_review
                    )

        await self.session.flush()
        await self.session.commit()

        # Re-attach in case the commit expired the instance.
        await self.session.refresh(summary)

        return _ResolveOutcome(
            summary=summary,
            toggle_was_flipped=toggle_was_flipped,
            deck_was_activated=deck_was_activated,
        )

    async def _assert_no_inflight_optimization_batch(
        self, org_id: UUID, summary_id: UUID
    ) -> None:
        """Mirror the in-flight batch guard from the prompt-update endpoint.

        Imports are local because the optimization workflow module is heavy and
        only needed on the resolve path.
        """
        from sqlalchemy import String as _SAString, cast

        from db.models.eval_dataset import EvalSimulationBatch
        from evals.optimization_workflow_service import _TERMINAL_STATUSES

        result = await self.session.execute(
            select(EvalSimulationBatch).where(
                EvalSimulationBatch.organization_id == org_id,
                EvalSimulationBatch.status.notin_(_TERMINAL_STATUSES),
                cast(EvalSimulationBatch.workflow_config, _SAString).ilike(
                    f'%"{summary_id}"%'
                ),
            )
        )
        for batch in result.scalars().all():
            kg_ids = (batch.workflow_config or {}).get(
                "knowledge_gap_summary_ids"
            ) or []
            if any(str(kg_id) == str(summary_id) for kg_id in kg_ids):
                raise GapStateConflictError(
                    f"An in-flight optimization batch ({batch.id}) already covers this summary",
                )

    # ── Public: resolved-by enrichment for KG list/detail responses ──────

    async def attach_resolved_by_asset_info(
        self, summaries: Iterable[KnowledgeGapSummary]
    ) -> None:
        """Populate transient ``resolved_by_asset_type`` and
        ``resolved_by_asset_title`` on each summary.

        Mirrors :meth:`KnowledgeGapService._attach_resolved_by_display_name` —
        the resolved-banner UI consumes these to render
        "Resolved with: <asset title>" without an extra round-trip.
        Bulk-loads titles in a single query per type. Best-effort: on any
        failure the attributes stay ``None`` and the UI falls back to the
        date-only banner.
        """
        summary_list = list(summaries)
        for s in summary_list:
            s.resolved_by_asset_type = None
            s.resolved_by_asset_title = None

        video_ids: set[UUID] = set()
        deck_ids: set[UUID] = set()
        for s in summary_list:
            vid = getattr(s, "resolved_by_organization_video_id", None)
            did = getattr(s, "resolved_by_presentation_deck_id", None)
            if vid is not None:
                video_ids.add(vid)
            if did is not None:
                deck_ids.add(did)

        if not video_ids and not deck_ids:
            return

        video_titles: dict[UUID, str] = {}
        deck_titles: dict[UUID, str] = {}

        if video_ids:
            try:
                rows = await self.session.execute(
                    select(
                        OrganizationVideo.id,
                        OrganizationVideo.title,
                        OrganizationVideo.original_filename,
                    ).where(OrganizationVideo.id.in_(video_ids))
                )
                for vid, title, filename in rows.all():
                    video_titles[vid] = title or filename or str(vid)
            except Exception:
                logger.debug(
                    "Could not enrich video titles for %d id(s)", len(video_ids)
                )

        if deck_ids:
            try:
                rows = await self.session.execute(
                    select(
                        PresentationDeck.id,
                        PresentationDeck.title,
                        PresentationDeck.filename,
                    ).where(PresentationDeck.id.in_(deck_ids))
                )
                for did, title, filename in rows.all():
                    deck_titles[did] = title or filename or str(did)
            except Exception:
                logger.debug(
                    "Could not enrich deck titles for %d id(s)", len(deck_ids)
                )

        for s in summary_list:
            vid = getattr(s, "resolved_by_organization_video_id", None)
            did = getattr(s, "resolved_by_presentation_deck_id", None)
            if vid is not None and vid in video_titles:
                s.resolved_by_asset_type = ASSET_TYPE_VIDEO
                s.resolved_by_asset_title = video_titles[vid]
            elif did is not None and did in deck_titles:
                s.resolved_by_asset_type = ASSET_TYPE_DECK
                s.resolved_by_asset_title = deck_titles[did]


# ── Module-level helpers (pure, easily unit-tested) ───────────────────────


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _tokenize(text: Optional[str]) -> list[str]:
    """Lower-case alpha-numeric tokens with stopwords removed.

    Pure-stdlib; intentionally simple. The ranker treats tokens as a bag of
    words for IDF weighting — no attempt at stemming or n-grams.
    """
    if not text:
        return []
    out: list[str] = []
    buf: list[str] = []
    for ch in text.lower():
        if ch.isalnum():
            buf.append(ch)
        else:
            if buf:
                token = "".join(buf)
                if len(token) > 2 and token not in _RANKING_STOPWORDS:
                    out.append(token)
                buf.clear()
    if buf:
        token = "".join(buf)
        if len(token) > 2 and token not in _RANKING_STOPWORDS:
            out.append(token)
    return out


def _compose_gap_text(summary: KnowledgeGapSummary) -> str:
    parts = [
        summary.topic or "",
        summary.summary or "",
        summary.suggested_action or "",
        summary.category or "",
    ]
    return "\n".join(p for p in parts if p)


def _compose_video_text(
    video: OrganizationVideo, segments: list[VideoSegment]
) -> str:
    parts: list[str] = []
    if video.title:
        parts.append(video.title)
    if video.description:
        parts.append(video.description)
    for seg in segments:
        parts.extend(
            p
            for p in (
                seg.label,
                seg.description,
                seg.visual_description,
                seg.speech_transcript,
                seg.scene_text,
                seg.ai_context,
                " ".join(seg.tags or [])
                if isinstance(seg.tags, list)
                else None,
            )
            if p
        )
    return "\n".join(parts)


def _compose_deck_text(
    deck: PresentationDeck, slides: list[PresentationSlide]
) -> str:
    parts: list[str] = []
    if deck.title:
        parts.append(deck.title)
    if deck.description:
        parts.append(deck.description)
    for slide in slides:
        parts.extend(
            p
            for p in (
                slide.title,
                slide.content_summary,
                slide.visual_description,
                slide.use_case,
                " ".join(slide.key_points or [])
                if isinstance(slide.key_points, list)
                else None,
                " ".join(slide.topics or [])
                if isinstance(slide.topics, list)
                else None,
            )
            if p
        )
    return "\n".join(parts)


def _compute_idf(token_lists: list[list[str]]) -> dict[str, float]:
    """Inverse document frequency over the candidate set.

    A token's IDF is high when it appears in few candidates. Using IDF rather
    than raw counts ensures a globally-common asset word doesn't drown the
    score for a candidate that uniquely matches the gap.
    """
    import math

    total = max(1, len(token_lists))
    df: dict[str, int] = {}
    for tokens in token_lists:
        for t in set(tokens):
            df[t] = df.get(t, 0) + 1
    return {t: math.log((total + 1) / (count + 1)) + 1.0 for t, count in df.items()}


def _relevance_score(
    gap_tokens: list[str],
    asset_tokens: list[str],
    idf: dict[str, float],
) -> float:
    """IDF-weighted overlap between the gap tokens and asset tokens.

    Both sides are de-duplicated before scoring so a single highly repeated
    word in the asset doesn't dominate. Score is non-negative; absolute
    magnitude is meaningless across different IDF tables, only the ranking
    within a single call matters.
    """
    if not gap_tokens or not asset_tokens:
        return 0.0
    gap_set = set(gap_tokens)
    asset_set = set(asset_tokens)
    common = gap_set & asset_set
    if not common:
        return 0.0
    return float(sum(idf.get(t, 1.0) for t in common))


def _render_video_for_prompt(
    video: OrganizationVideo, segments: list[VideoSegment]
) -> str:
    """Bounded video content payload for the validation prompt."""
    header_lines: list[str] = [f"Video: {video.title or video.original_filename or video.id}"]
    if video.description:
        header_lines.append(f"Description: {video.description}")

    body_blocks: list[str] = []
    for seg in segments:
        seg_parts: list[str] = []
        seg_label = seg.label or f"Segment {seg.segment_order}"
        time_str = (
            f"[{_format_seconds(seg.start_time_seconds)}–"
            f"{_format_seconds(seg.end_time_seconds)}] "
        )
        seg_parts.append(f"### {time_str}{seg_label}")
        for label, value in (
            ("description", seg.description),
            ("visual", seg.visual_description),
            ("speech", seg.speech_transcript),
            ("on-screen text", seg.scene_text),
            ("ai context", seg.ai_context),
        ):
            if value:
                seg_parts.append(f"{label}: {value}")
        body_blocks.append("\n".join(seg_parts))

    full = "\n".join(header_lines) + "\n\n" + "\n\n".join(body_blocks)
    return _truncate_for_prompt(full)


def _render_deck_for_prompt(
    deck: PresentationDeck, slides: list[PresentationSlide]
) -> str:
    """Bounded deck content payload for the validation prompt."""
    header_lines: list[str] = [f"Deck: {deck.title or deck.filename or deck.id}"]
    if deck.description:
        header_lines.append(f"Description: {deck.description}")

    body_blocks: list[str] = []
    for slide in slides:
        slide_parts: list[str] = [f"### Slide {slide.slide_number}: {slide.title}"]
        if slide.content_summary:
            slide_parts.append(f"summary: {slide.content_summary}")
        if slide.key_points:
            kp = (
                ", ".join(slide.key_points)
                if isinstance(slide.key_points, list)
                else str(slide.key_points)
            )
            slide_parts.append(f"key points: {kp}")
        if slide.visual_description:
            slide_parts.append(f"visual: {slide.visual_description}")
        if slide.topics:
            topics = (
                ", ".join(slide.topics)
                if isinstance(slide.topics, list)
                else str(slide.topics)
            )
            slide_parts.append(f"topics: {topics}")
        if slide.use_case:
            slide_parts.append(f"use case: {slide.use_case}")
        body_blocks.append("\n".join(slide_parts))

    full = "\n".join(header_lines) + "\n\n" + "\n\n".join(body_blocks)
    return _truncate_for_prompt(full)


def _truncate_for_prompt(text: str) -> str:
    if len(text) <= _VALIDATION_ASSET_CONTENT_CHAR_BUDGET:
        return text
    head = text[: _VALIDATION_ASSET_CONTENT_CHAR_BUDGET - 200]
    return head + "\n\n[…asset content truncated…]"


def _format_seconds(seconds: Optional[float]) -> str:
    if seconds is None:
        return "?"
    minutes = int(seconds // 60)
    secs = int(seconds % 60)
    return f"{minutes}:{secs:02d}"
