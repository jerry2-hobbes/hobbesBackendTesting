"""
Unit tests for the Knowledge Gap → Asset Attachment service.

Focused on the pure-function ranking / scoring helpers and the service-layer
guard checks that don't require a real database. Integration paths
(``validate_asset_against_gap`` happy path, ``resolve_gap_with_asset``
locking, RLS) belong in a higher-level integration test suite that has a
postgres fixture; those are intentionally out of scope here.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Optional
from uuid import uuid4

import pytest

from evals.knowledge_gap_asset_service import (
    ASSET_TYPE_DECK,
    ASSET_TYPE_VIDEO,
    ATTACHABLE_CATEGORIES,
    AssetRef,
    AssetNotReadyError,
    GapNotAttachableError,
    GapNotFoundError,
    InvalidAssetForCategoryError,
    KGAssetServiceError,
    KnowledgeGapAssetService,
    SEGMENT_MISMATCH_ALLOWED_TYPES,
    ToggleState,
    ValidationResult,
    _BATCH_VALIDATION_LIMIT_MAX,
    _compute_idf,
    _get_batch_concurrency,
    _relevance_score,
    _tokenize,
)


# ── Pure helper tests ────────────────────────────────────────────────────


class TestTokenize:
    def test_strips_stopwords_and_short_tokens(self):
        text = "The agent did not answer the pricing question"
        tokens = _tokenize(text)
        assert "agent" in tokens
        assert "answer" in tokens
        assert "pricing" in tokens
        assert "question" in tokens
        # stopwords excluded
        assert "the" not in tokens
        assert "did" not in tokens
        assert "not" not in tokens

    def test_lowercases_and_handles_punctuation(self):
        tokens = _tokenize("Pricing! For Enterprise-Tier customers?")
        assert "pricing" in tokens
        assert "enterprise" in tokens
        assert "tier" in tokens
        assert "customers" in tokens

    def test_empty_input(self):
        assert _tokenize(None) == []
        assert _tokenize("") == []

    def test_skips_two_letter_tokens(self):
        # By design: stopword-ish single-letter / two-letter noise is dropped.
        tokens = _tokenize("ai is a tool we use")
        assert "ai" not in tokens  # length 2 → skipped
        assert "tool" in tokens


class TestRelevanceScoring:
    def test_zero_score_with_no_overlap(self):
        idf = _compute_idf([["alpha", "beta"], ["gamma", "delta"]])
        score = _relevance_score(["foo", "bar"], ["alpha", "beta"], idf)
        assert score == 0.0

    def test_higher_score_for_unique_overlap(self):
        # "rare" appears in 1/3 candidates → higher IDF than "common" in 3/3
        token_lists = [
            ["common", "rare"],
            ["common", "foo"],
            ["common", "bar"],
        ]
        idf = _compute_idf(token_lists)
        gap = ["common", "rare"]
        score_unique = _relevance_score(gap, ["common", "rare"], idf)
        score_only_common = _relevance_score(gap, ["common", "qux"], idf)
        assert score_unique > score_only_common

    def test_dedupes_repeated_tokens(self):
        idf = _compute_idf([["x", "y", "z"]])
        # asset repeats "x" 100 times — score must not depend on multiplicity
        score_one = _relevance_score(["x"], ["x"], idf)
        score_many = _relevance_score(["x"], ["x"] * 100, idf)
        assert score_one == score_many


# ── Service guard tests ───────────────────────────────────────────────────


def _make_summary(*, resolution_type: str = "other", category: str = "missing_knowledge") -> SimpleNamespace:
    """Lightweight stand-in for a KnowledgeGapSummary row.

    The service only reads a handful of attributes during the guards; using a
    SimpleNamespace keeps these unit tests entirely off the database.
    """
    return SimpleNamespace(
        id=uuid4(),
        organization_id=uuid4(),
        resolution_type=resolution_type,
        category=category,
        status="active",
        topic="ICP / pricing question",
        summary="The agent did not answer pricing for the enterprise tier.",
        suggested_action="Surface enterprise pricing in the agent's knowledge.",
    )


class TestGapAttachableGuard:
    def test_attachable_categories_constant(self):
        assert ATTACHABLE_CATEGORIES == frozenset(
            {"missing_knowledge", "segment_mismatch"}
        )

    def test_passes_for_other_resolution_in_attachable_category(self):
        # Should NOT raise.
        KnowledgeGapAssetService._assert_gap_attachable(
            _make_summary(resolution_type="other", category="missing_knowledge")
        )
        KnowledgeGapAssetService._assert_gap_attachable(
            _make_summary(resolution_type="other", category="segment_mismatch")
        )

    def test_rejects_prompt_update_resolution_type(self):
        with pytest.raises(GapNotAttachableError):
            KnowledgeGapAssetService._assert_gap_attachable(
                _make_summary(resolution_type="prompt_update", category="missing_knowledge")
            )

    def test_rejects_null_resolution_type(self):
        with pytest.raises(GapNotAttachableError):
            KnowledgeGapAssetService._assert_gap_attachable(
                _make_summary(resolution_type=None, category="missing_knowledge")
            )

    def test_rejects_non_attachable_category(self):
        # unanswered_question is resolved via training session, not asset
        # attachment; repeated_question and user_dissatisfaction are not
        # asset-resolvable either.
        with pytest.raises(GapNotAttachableError):
            KnowledgeGapAssetService._assert_gap_attachable(
                _make_summary(resolution_type="other", category="unanswered_question")
            )
        with pytest.raises(GapNotAttachableError):
            KnowledgeGapAssetService._assert_gap_attachable(
                _make_summary(resolution_type="other", category="repeated_question")
            )
        with pytest.raises(GapNotAttachableError):
            KnowledgeGapAssetService._assert_gap_attachable(
                _make_summary(resolution_type="other", category="user_dissatisfaction")
            )


class TestAssetTypeForCategoryGuard:
    def test_segment_mismatch_only_allows_video(self):
        # Pass.
        KnowledgeGapAssetService._assert_asset_type_for_category(
            asset_type=ASSET_TYPE_VIDEO, category="segment_mismatch"
        )
        # Reject.
        with pytest.raises(InvalidAssetForCategoryError):
            KnowledgeGapAssetService._assert_asset_type_for_category(
                asset_type=ASSET_TYPE_DECK, category="segment_mismatch"
            )

    def test_other_categories_allow_both_types(self):
        for category in ("missing_knowledge",):
            KnowledgeGapAssetService._assert_asset_type_for_category(
                asset_type=ASSET_TYPE_VIDEO, category=category
            )
            KnowledgeGapAssetService._assert_asset_type_for_category(
                asset_type=ASSET_TYPE_DECK, category=category
            )

    def test_constants_match_specification(self):
        assert SEGMENT_MISMATCH_ALLOWED_TYPES == frozenset({"video"})


class TestRequiredToggleKey:
    def test_video_maps_to_use_all_videos(self):
        assert (
            KnowledgeGapAssetService.get_required_toggle_key(ASSET_TYPE_VIDEO)
            == "use_all_videos"
        )

    def test_deck_maps_to_use_active_deck(self):
        assert (
            KnowledgeGapAssetService.get_required_toggle_key(ASSET_TYPE_DECK)
            == "use_active_deck"
        )

    def test_unknown_raises(self):
        with pytest.raises(ValueError):
            KnowledgeGapAssetService.get_required_toggle_key("documentation_page")


# ── Asset readiness tests (with monkeypatched count helpers) ─────────────


class _FakeSession:
    """Minimal session stand-in — the readiness helpers don't actually use it."""

    def __init__(self) -> None:
        self.executes: list = []

    async def execute(self, _stmt):  # pragma: no cover — overridden per-test
        raise NotImplementedError


class _RowsResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _RowsSession(_FakeSession):
    def __init__(self, rows):
        super().__init__()
        self._rows = rows

    async def execute(self, stmt):
        self.executes.append(stmt)
        return _RowsResult(self._rows)


class _RelationshipRaises(SimpleNamespace):
    @property
    def slides(self):  # pragma: no cover - test fails if this is accessed
        raise AssertionError("slides relationship should not be lazy-loaded")

    @property
    def segments(self):  # pragma: no cover - test fails if this is accessed
        raise AssertionError("segments relationship should not be lazy-loaded")


class TestRenderAssetText:
    @pytest.mark.asyncio
    async def test_deck_renderer_queries_slides_without_touching_relationship(self):
        deck = _RelationshipRaises(
            id=uuid4(),
            title="Implementation Add-On",
            filename="implementation.pdf",
            description="Implementation package details",
        )
        slide = SimpleNamespace(
            slide_number=1,
            title="Implementation Scope",
            content_summary="Managed implementation covers configuration.",
            key_points=["configuration", "timeline"],
            visual_description="Scope overview",
            topics=["implementation"],
            use_case="Explain implementation services",
        )
        service = KnowledgeGapAssetService(_RowsSession([slide]))  # type: ignore[arg-type]

        rendered = await service._render_asset_text(ASSET_TYPE_DECK, deck)

        assert "Implementation Scope" in rendered
        assert "Managed implementation covers configuration." in rendered
        assert len(service.session.executes) == 1

    @pytest.mark.asyncio
    async def test_video_renderer_queries_segments_without_touching_relationship(self):
        video = _RelationshipRaises(
            id=uuid4(),
            title="Implementation Walkthrough",
            original_filename="implementation.mp4",
            description="Implementation video",
        )
        segment = SimpleNamespace(
            segment_order=1,
            start_time_seconds=0,
            end_time_seconds=30,
            label="Managed implementation",
            description="Describes implementation add-on details.",
            visual_description="Implementation slide",
            speech_transcript="The add-on includes setup and configuration.",
            scene_text="Implementation",
            ai_context=None,
        )
        service = KnowledgeGapAssetService(_RowsSession([segment]))  # type: ignore[arg-type]

        rendered = await service._render_asset_text(ASSET_TYPE_VIDEO, video)

        assert "Managed implementation" in rendered
        assert "The add-on includes setup and configuration." in rendered
        assert len(service.session.executes) == 1


class TestVideoReadiness:
    @pytest.mark.asyncio
    async def test_ready_requires_status_and_segments(self, monkeypatch):
        service = KnowledgeGapAssetService(_FakeSession())  # type: ignore[arg-type]
        monkeypatch.setattr(service, "_video_segment_count", _async_const(3))

        ready_video = SimpleNamespace(id=uuid4(), status="ready")
        ready, meta = await service._is_video_ready(ready_video)
        assert ready is True
        assert meta == {"current_status": "ready", "segment_count": 3}

    @pytest.mark.asyncio
    async def test_not_ready_when_status_pending(self, monkeypatch):
        service = KnowledgeGapAssetService(_FakeSession())  # type: ignore[arg-type]
        monkeypatch.setattr(service, "_video_segment_count", _async_const(3))

        pending_video = SimpleNamespace(id=uuid4(), status="pending")
        ready, meta = await service._is_video_ready(pending_video)
        assert ready is False
        assert meta == {"current_status": "pending", "segment_count": 3}

    @pytest.mark.asyncio
    async def test_not_ready_when_zero_segments(self, monkeypatch):
        """Critical: a status='ready' video with no segments is unusable."""
        service = KnowledgeGapAssetService(_FakeSession())  # type: ignore[arg-type]
        monkeypatch.setattr(service, "_video_segment_count", _async_const(0))

        unsegmented_video = SimpleNamespace(id=uuid4(), status="ready")
        ready, meta = await service._is_video_ready(unsegmented_video)
        assert ready is False
        assert meta == {"current_status": "ready", "segment_count": 0}


class TestDeckReadiness:
    @pytest.mark.asyncio
    async def test_ready_requires_total_and_loaded_slides(self, monkeypatch):
        service = KnowledgeGapAssetService(_FakeSession())  # type: ignore[arg-type]
        monkeypatch.setattr(service, "_deck_slide_count", _async_const(5))

        deck = SimpleNamespace(id=uuid4(), total_slides=5)
        ready, meta = await service._is_deck_ready(deck)
        assert ready is True
        assert meta == {"total_slides": 5, "slide_count": 5}

    @pytest.mark.asyncio
    async def test_not_ready_when_total_zero(self, monkeypatch):
        """Right after upload total_slides=0; the deck is mid-extraction."""
        service = KnowledgeGapAssetService(_FakeSession())  # type: ignore[arg-type]
        monkeypatch.setattr(service, "_deck_slide_count", _async_const(0))

        deck = SimpleNamespace(id=uuid4(), total_slides=0)
        ready, _ = await service._is_deck_ready(deck)
        assert ready is False

    @pytest.mark.asyncio
    async def test_not_ready_when_no_slides_loaded(self, monkeypatch):
        """total_slides was set but the slide rows aren't inserted yet."""
        service = KnowledgeGapAssetService(_FakeSession())  # type: ignore[arg-type]
        monkeypatch.setattr(service, "_deck_slide_count", _async_const(0))

        deck = SimpleNamespace(id=uuid4(), total_slides=10)
        ready, meta = await service._is_deck_ready(deck)
        assert ready is False
        assert meta == {"total_slides": 10, "slide_count": 0}


class TestAssertAssetReady:
    @pytest.mark.asyncio
    async def test_raises_with_video_meta_when_unready(self, monkeypatch):
        service = KnowledgeGapAssetService(_FakeSession())  # type: ignore[arg-type]
        monkeypatch.setattr(service, "_video_segment_count", _async_const(0))

        with pytest.raises(AssetNotReadyError) as exc_info:
            await service._assert_asset_ready(
                ASSET_TYPE_VIDEO,
                SimpleNamespace(id=uuid4(), status="ready"),
            )
        body = exc_info.value.body
        assert body["asset_type"] == ASSET_TYPE_VIDEO
        assert body["current_status"] == "ready"
        assert body["segment_count"] == 0

    @pytest.mark.asyncio
    async def test_raises_with_deck_meta_when_unready(self, monkeypatch):
        service = KnowledgeGapAssetService(_FakeSession())  # type: ignore[arg-type]
        monkeypatch.setattr(service, "_deck_slide_count", _async_const(0))

        with pytest.raises(AssetNotReadyError) as exc_info:
            await service._assert_asset_ready(
                ASSET_TYPE_DECK,
                SimpleNamespace(id=uuid4(), total_slides=0),
            )
        body = exc_info.value.body
        assert body["asset_type"] == ASSET_TYPE_DECK
        assert body["total_slides"] == 0
        assert body["slide_count"] == 0


# ── Batch validation tests ────────────────────────────────────────────────


class _BatchTestStubs:
    """Reusable test fixtures for the batch-validate path.

    The batch service method only touches ``self.session`` for
    ``_load_summary_for_org`` + ``_assert_gap_attachable``; all per-asset work
    runs through the injected ``session_factory`` and a fresh service
    instance. We stub both layers without a real database.
    """

    @staticmethod
    def make_service_with_summary(
        summary,
        *,
        load_raises: Optional[Exception] = None,
    ) -> KnowledgeGapAssetService:
        service = KnowledgeGapAssetService(_FakeSession())  # type: ignore[arg-type]

        async def _load_stub(_summary_id, _org_id):
            if load_raises is not None:
                raise load_raises
            return summary

        # Patch the loader so we don't need real DB rows.
        service._load_summary_for_org = _load_stub  # type: ignore[assignment]
        return service

    @staticmethod
    def make_session_factory():
        """Return an async context manager factory yielding a fresh stub session.

        The contained session never gets touched because ``validate_asset_against_gap``
        is fully patched on the inner service in these tests.
        """

        class _Ctx:
            async def __aenter__(self):
                return _FakeSession()

            async def __aexit__(self, *_):
                return False

        def factory():
            return _Ctx()

        return factory


def _make_validation_result(asset_ref: AssetRef) -> ValidationResult:
    return ValidationResult(
        status="completed",
        verdict="addresses",
        confidence=0.9,
        snippets=[],
        rationale="ok",
        cached=False,
        asset_ref=asset_ref,
        required_toggle=ToggleState(
            key="use_all_videos" if asset_ref.asset_type == ASSET_TYPE_VIDEO else "use_active_deck",
            currently_enabled=True,
        ),
        deck_activation_needed=False,
    )


class TestBatchValidate:
    @pytest.mark.asyncio
    async def test_returns_per_row_results_on_success(self, monkeypatch):
        summary = _make_summary()
        service = _BatchTestStubs.make_service_with_summary(summary)

        refs = [
            AssetRef(asset_type=ASSET_TYPE_VIDEO, asset_id=uuid4()),
            AssetRef(asset_type=ASSET_TYPE_VIDEO, asset_id=uuid4()),
        ]

        async def _validate_stub(self, *, summary_id, asset_ref, user_id, org_id):
            return _make_validation_result(asset_ref)

        monkeypatch.setattr(
            KnowledgeGapAssetService,
            "validate_asset_against_gap",
            _validate_stub,
        )

        rows = await service.batch_validate_assets_against_gap(
            summary_id=summary.id,
            asset_refs=refs,
            user_id=None,
            org_id=summary.organization_id,
            session_factory=_BatchTestStubs.make_session_factory(),
        )

        assert len(rows) == 2
        for asset_ref, result, err in rows:
            assert err is None
            assert result is not None
            assert result.verdict == "addresses"
            assert result.asset_ref == asset_ref

    @pytest.mark.asyncio
    async def test_continues_on_per_row_exception(self, monkeypatch):
        summary = _make_summary()
        service = _BatchTestStubs.make_service_with_summary(summary)

        good_id = uuid4()
        bad_id = uuid4()
        refs = [
            AssetRef(asset_type=ASSET_TYPE_VIDEO, asset_id=good_id),
            AssetRef(asset_type=ASSET_TYPE_VIDEO, asset_id=bad_id),
        ]

        async def _validate_stub(self, *, summary_id, asset_ref, user_id, org_id):
            if asset_ref.asset_id == bad_id:
                raise RuntimeError("simulated downstream failure")
            return _make_validation_result(asset_ref)

        monkeypatch.setattr(
            KnowledgeGapAssetService,
            "validate_asset_against_gap",
            _validate_stub,
        )

        rows = await service.batch_validate_assets_against_gap(
            summary_id=summary.id,
            asset_refs=refs,
            user_id=None,
            org_id=summary.organization_id,
            session_factory=_BatchTestStubs.make_session_factory(),
        )

        good_row = next(r for r in rows if r[0].asset_id == good_id)
        bad_row = next(r for r in rows if r[0].asset_id == bad_id)
        assert good_row[1] is not None and good_row[2] is None
        assert bad_row[1] is None and isinstance(bad_row[2], KGAssetServiceError)
        assert "simulated downstream failure" in str(bad_row[2])

    @pytest.mark.asyncio
    async def test_propagates_kg_service_error_per_row(self, monkeypatch):
        summary = _make_summary()
        service = _BatchTestStubs.make_service_with_summary(summary)

        refs = [AssetRef(asset_type=ASSET_TYPE_VIDEO, asset_id=uuid4())]

        async def _validate_stub(self, *, summary_id, asset_ref, user_id, org_id):
            raise AssetNotReadyError(
                "asset not ready",
                body={"asset_type": ASSET_TYPE_VIDEO, "segment_count": 0},
            )

        monkeypatch.setattr(
            KnowledgeGapAssetService,
            "validate_asset_against_gap",
            _validate_stub,
        )

        rows = await service.batch_validate_assets_against_gap(
            summary_id=summary.id,
            asset_refs=refs,
            user_id=None,
            org_id=summary.organization_id,
            session_factory=_BatchTestStubs.make_session_factory(),
        )

        assert len(rows) == 1
        _, result, err = rows[0]
        assert result is None
        assert isinstance(err, AssetNotReadyError)
        assert err.code == "asset_not_ready"

    @pytest.mark.asyncio
    async def test_respects_concurrency_cap(self, monkeypatch):
        summary = _make_summary()
        service = _BatchTestStubs.make_service_with_summary(summary)

        refs = [
            AssetRef(asset_type=ASSET_TYPE_VIDEO, asset_id=uuid4())
            for _ in range(8)
        ]

        active = 0
        peak = 0
        gate = asyncio.Event()

        async def _validate_stub(self, *, summary_id, asset_ref, user_id, org_id):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            # Yield once so all gathered tasks can pile up in the semaphore
            # queue before any of them release.
            await asyncio.sleep(0)
            await gate.wait()
            active -= 1
            return _make_validation_result(asset_ref)

        monkeypatch.setattr(
            KnowledgeGapAssetService,
            "validate_asset_against_gap",
            _validate_stub,
        )

        async def _release_after_a_tick():
            # Give the gather a few event-loop ticks to populate the
            # semaphore, then open the gate so all tasks complete.
            for _ in range(3):
                await asyncio.sleep(0)
            gate.set()

        release_task = asyncio.create_task(_release_after_a_tick())

        await service.batch_validate_assets_against_gap(
            summary_id=summary.id,
            asset_refs=refs,
            user_id=None,
            org_id=summary.organization_id,
            session_factory=_BatchTestStubs.make_session_factory(),
            concurrency=3,
        )
        await release_task

        # The cap should hold even though 8 tasks were submitted.
        assert peak <= 3

    @pytest.mark.asyncio
    async def test_top_level_gap_not_found_raises(self):
        service = _BatchTestStubs.make_service_with_summary(
            None,
            load_raises=GapNotFoundError("missing"),
        )

        with pytest.raises(GapNotFoundError):
            await service.batch_validate_assets_against_gap(
                summary_id=uuid4(),
                asset_refs=[
                    AssetRef(asset_type=ASSET_TYPE_VIDEO, asset_id=uuid4())
                ],
                user_id=None,
                org_id=uuid4(),
                session_factory=_BatchTestStubs.make_session_factory(),
            )

    @pytest.mark.asyncio
    async def test_top_level_gap_not_attachable_raises(self):
        # prompt_update gaps are blocked at the top-level guard.
        summary = _make_summary(resolution_type="prompt_update")
        service = _BatchTestStubs.make_service_with_summary(summary)

        with pytest.raises(GapNotAttachableError):
            await service.batch_validate_assets_against_gap(
                summary_id=summary.id,
                asset_refs=[
                    AssetRef(asset_type=ASSET_TYPE_VIDEO, asset_id=uuid4())
                ],
                user_id=None,
                org_id=summary.organization_id,
                session_factory=_BatchTestStubs.make_session_factory(),
            )

    @pytest.mark.asyncio
    async def test_empty_asset_refs_returns_empty(self):
        summary = _make_summary()
        service = _BatchTestStubs.make_service_with_summary(summary)

        # Should NOT raise, should NOT touch the session factory.
        rows = await service.batch_validate_assets_against_gap(
            summary_id=summary.id,
            asset_refs=[],
            user_id=None,
            org_id=summary.organization_id,
            session_factory=_BatchTestStubs.make_session_factory(),
        )
        assert rows == []

    @pytest.mark.asyncio
    async def test_too_many_asset_refs_raises(self):
        summary = _make_summary()
        service = _BatchTestStubs.make_service_with_summary(summary)

        too_many = [
            AssetRef(asset_type=ASSET_TYPE_VIDEO, asset_id=uuid4())
            for _ in range(_BATCH_VALIDATION_LIMIT_MAX + 1)
        ]

        with pytest.raises(ValueError):
            await service.batch_validate_assets_against_gap(
                summary_id=summary.id,
                asset_refs=too_many,
                user_id=None,
                org_id=summary.organization_id,
                session_factory=_BatchTestStubs.make_session_factory(),
            )


class TestBatchConcurrencyEnv:
    def test_default_when_unset(self, monkeypatch):
        monkeypatch.delenv("KG_BATCH_VALIDATE_CONCURRENCY", raising=False)
        assert _get_batch_concurrency() == 2

    def test_clamps_to_max(self, monkeypatch):
        monkeypatch.setenv("KG_BATCH_VALIDATE_CONCURRENCY", "999")
        assert _get_batch_concurrency() == 4  # _BATCH_VALIDATION_CONCURRENCY_MAX

    def test_clamps_floor_to_one(self, monkeypatch):
        monkeypatch.setenv("KG_BATCH_VALIDATE_CONCURRENCY", "0")
        assert _get_batch_concurrency() == 1
        monkeypatch.setenv("KG_BATCH_VALIDATE_CONCURRENCY", "-5")
        assert _get_batch_concurrency() == 1

    def test_falls_back_on_garbage(self, monkeypatch):
        monkeypatch.setenv("KG_BATCH_VALIDATE_CONCURRENCY", "not-a-number")
        assert _get_batch_concurrency() == 2


# ── Helpers ───────────────────────────────────────────────────────────────


def _async_const(value):
    """Build an async-callable that ignores its args and returns ``value``."""

    async def _inner(*_args, **_kwargs):
        return value

    return _inner
