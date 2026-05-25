from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from prompt_optimizer.pipeline import PromptOptimizationPipeline
from prompt_optimizer.schemas.models import (
    ChangeAction,
    CorrectionOutput,
    EvaluatorScore,
    FailurePattern,
    FeedbackOutput,
    LowScoreTrace,
    OptimizationConfig,
    OptimizationRunStatus,
    PromptChange,
    ResponsibleSection,
    TraceFetchResult,
)
from prompt_optimizer.services.prompt_service import PromptSection


def _prompt_sections() -> list[PromptSection]:
    return [
        PromptSection(
            name="INTRO",
            header="## INTRO",
            content="## INTRO\nStart with the current intro.\n",
            line_start=1,
            line_end=6,
            heading_level=2,
            policy_prompt_name="get_structured_conversation_flow",
            section_type="COMPANY",
            policy_anchor_name="INTRO",
            edit_mode="full_section",
            editable_line_start=1,
            editable_line_end=6,
        ),
        PromptSection(
            name="GUARDRAILS",
            header="## GUARDRAILS",
            content="## GUARDRAILS\nDo not alter.\n",
            line_start=7,
            line_end=10,
            heading_level=2,
            policy_prompt_name="guardrails",
            section_type="LOCKED",
            policy_anchor_name="GUARDRAILS",
            edit_mode="none",
        ),
    ]


def _low_score_fetch_result() -> TraceFetchResult:
    now = datetime.now(timezone.utc)
    return TraceFetchResult(
        organization_id="org-1",
        prompt_name="demo-prompt",
        since_date=now,
        until_date=now,
        total_traces=1,
        traces_with_scores=1,
        processed_trace_ids=["trace-1"],
        low_score_traces=[
            LowScoreTrace(
                trace_id="trace-1",
                low_score_evaluators=[
                    EvaluatorScore(
                        evaluator_name="custom::intro",
                        score=0.4,
                        raw_score=40.0,
                    )
                ],
                all_scores=[
                    EvaluatorScore(
                        evaluator_name="custom::intro",
                        score=0.4,
                        raw_score=40.0,
                    )
                ],
                transcript="Hello there",
                input_data={"persona": "outbound buyer"},
            )
        ],
    )


def _real_feedback() -> FeedbackOutput:
    return FeedbackOutput(
        failure_patterns=[
            FailurePattern(
                pattern_id="P1",
                pattern_name="Intro feels generic",
                description="The intro does not match the requested outbound tone.",
                evaluators_affected=["custom::intro"],
                example_reasoning=["The opening is too broad."],
                severity="medium",
            )
        ],
        responsible_sections=[
            ResponsibleSection(
                section_name="INTRO",
                section_header="## INTRO",
                line_start=1,
                line_end=6,
                issues=["The intro is too generic"],
                related_patterns=["P1"],
                confidence=0.9,
                policy_prompt_name="get_structured_conversation_flow",
                section_type="COMPANY",
                policy_anchor_name="INTRO",
                editable_line_start=1,
                editable_line_end=6,
                edit_mode="full_section",
            )
        ],
        severity_ranking=["P1"],
        summary="The intro should be more direct for outbound buyers.",
        total_traces_analyzed=1,
        total_low_scores=1,
    )


def _mixed_feedback() -> FeedbackOutput:
    return FeedbackOutput(
        failure_patterns=[
            FailurePattern(
                pattern_id="P1",
                pattern_name="Intro feels generic",
                description="The intro does not match the requested outbound tone.",
                evaluators_affected=["custom::intro"],
                example_reasoning=["The opening is too broad."],
                severity="medium",
            ),
            FailurePattern(
                pattern_id="P2",
                pattern_name="Tool usage issue",
                description="The prompt incorrectly describes a tool argument.",
                evaluators_affected=["tool_usage"],
                example_reasoning=["The agent uses the wrong tool parameters."],
                severity="high",
            ),
        ],
        responsible_sections=[
            ResponsibleSection(
                section_name="INTRO",
                section_header="## INTRO",
                line_start=1,
                line_end=6,
                issues=["The intro is too generic"],
                related_patterns=["P1"],
                confidence=0.9,
                policy_prompt_name="get_structured_conversation_flow",
                section_type="COMPANY",
                policy_anchor_name="INTRO",
                editable_line_start=1,
                editable_line_end=6,
                edit_mode="full_section",
            ),
            ResponsibleSection(
                section_name="TOOL_USAGE",
                section_header="## TOOL SYSTEM",
                line_start=11,
                line_end=20,
                issues=["Tool arguments are described incorrectly"],
                related_patterns=["P2"],
                confidence=0.9,
                policy_prompt_name="get_tool_usage_instructions",
                section_type="LOCKED",
                policy_anchor_name="TOOL_USAGE",
                edit_mode="none",
            ),
        ],
        severity_ranking=["P2", "P1"],
        summary="Evidence includes both intro and tool-usage issues.",
        total_traces_analyzed=1,
        total_low_scores=2,
    )


def test_requested_change_feedback_only_targets_editable_sections():
    pipeline = PromptOptimizationPipeline.__new__(PromptOptimizationPipeline)

    feedback = pipeline._build_requested_change_feedback(
        config=OptimizationConfig(
            organization_id="org-1",
            optimization_intent="targeted_revision",
            improvement_request="Make the intro more direct for outbound buyers",
            target_policy_prompt_names=["get_structured_conversation_flow"],
        ),
        prompt_sections=_prompt_sections(),
    )

    assert feedback is not None
    assert feedback.failure_patterns[0].pattern_id == "requested_change"
    assert [section.section_name for section in feedback.responsible_sections] == ["INTRO"]


def test_targeted_revision_merge_drops_evidence_outside_requested_scope():
    pipeline = PromptOptimizationPipeline.__new__(PromptOptimizationPipeline)

    requested_feedback = pipeline._build_requested_change_feedback(
        config=OptimizationConfig(
            organization_id="org-1",
            optimization_intent="targeted_revision",
            improvement_request="Make the intro more direct for outbound buyers",
            target_policy_prompt_names=["get_structured_conversation_flow"],
        ),
        prompt_sections=_prompt_sections(),
    )

    merged = pipeline._merge_targeted_revision_feedback(
        requested_feedback=requested_feedback,
        evidence_feedback=_mixed_feedback(),
    )

    assert merged is not None
    assert {pattern.pattern_id for pattern in merged.failure_patterns} == {"requested_change", "P1"}
    assert all(
        section.policy_prompt_name == "get_structured_conversation_flow"
        for section in merged.responsible_sections
    )
    assert "tool-usage" not in merged.summary.lower()


@pytest.mark.asyncio
async def test_targeted_revision_first_pass_prioritizes_requested_change_guidance():
    pipeline = PromptOptimizationPipeline.__new__(PromptOptimizationPipeline)
    pipeline.trace_fetcher = MagicMock()
    pipeline.ab_test_service = MagicMock()
    pipeline.prompt_uploader = MagicMock()

    pipeline.tracking_service = SimpleNamespace(
        get_organization_name=AsyncMock(return_value="Demo"),
        create_run=AsyncMock(return_value="run-1"),
        update_run_status=AsyncMock(),
        update_run_traces=AsyncMock(),
        update_run_analysis=AsyncMock(),
        update_run_preview=AsyncMock(),
        get_processed_trace_ids=AsyncMock(return_value=[]),
        get_last_run_date=AsyncMock(return_value=None),
    )
    pipeline.prompt_service = SimpleNamespace(
        find_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_prompt_from_langfuse=MagicMock(
            return_value=("## INTRO\nCurrent intro\n", SimpleNamespace(version="64"))
        ),
        parse_sections=MagicMock(return_value=_prompt_sections()),
    )
    pipeline.feedback_agent = SimpleNamespace(analyze=AsyncMock(return_value=_real_feedback()))
    pipeline.correction_agent = SimpleNamespace(
        generate_corrections=AsyncMock(
            return_value=CorrectionOutput(
                changes=[
                    PromptChange(
                        change_id="C1",
                        action=ChangeAction.MODIFY,
                        section_name="INTRO",
                        section_header="## INTRO",
                        line_start=1,
                        line_end=2,
                        original_text="Current intro",
                        new_text="Requested intro update.",
                        rationale="Match the user-requested intro revision.",
                        related_patterns=["requested_change"],
                        priority=1,
                    )
                ],
                summary="Requested intro update.",
                total_lines_affected=2,
                change_scope_percent=5.0,
                warnings=[],
            )
        )
    )
    pipeline.rewriter_agent = SimpleNamespace(
        apply_changes=MagicMock(
            return_value=SimpleNamespace(
                changes_applied=["C1"],
                changes_skipped=[],
                validation_errors=[],
                diff_summary="- Current intro\n+ Requested intro update.",
                updated_prompt="## INTRO\nRequested intro update.\n",
            )
        )
    )
    pipeline._preflight_custom_eval_scoring = AsyncMock(side_effect=lambda **kwargs: kwargs["fetch_result"])
    pipeline._load_traces_from_eval_batch = AsyncMock(return_value=_low_score_fetch_result())

    result = await PromptOptimizationPipeline.run(
        pipeline,
        OptimizationConfig(
            organization_id="org-1",
            source_eval_batch_id="batch-1",
            optimization_intent="targeted_revision",
            improvement_request="Make the intro more direct for outbound buyers",
            improvement_focus_summary="opening and first response for outbound buyers",
            unchanged_areas_summary="Keep qualification logic unchanged",
            target_policy_prompt_names=["get_structured_conversation_flow"],
            pause_before_apply=True,
        ),
    )

    assert result.status == OptimizationRunStatus.REVIEW
    assert pipeline.correction_agent.generate_corrections.await_count == 1
    first_call = pipeline.correction_agent.generate_corrections.await_args.kwargs
    assert first_call["feedback"].failure_patterns[0].pattern_id == "requested_change"
    assert first_call["feedback"].responsible_sections[0].policy_prompt_name == "get_structured_conversation_flow"


@pytest.mark.asyncio
async def test_targeted_revision_preview_mode_skips_trace_fetch_and_still_generates_review():
    pipeline = PromptOptimizationPipeline.__new__(PromptOptimizationPipeline)
    pipeline.trace_fetcher = SimpleNamespace(fetch_traces_with_scores=AsyncMock())
    pipeline.ab_test_service = MagicMock()
    pipeline.prompt_uploader = MagicMock()

    pipeline.tracking_service = SimpleNamespace(
        get_organization_name=AsyncMock(return_value="Demo"),
        create_run=AsyncMock(return_value="run-1"),
        update_run_status=AsyncMock(),
        update_run_traces=AsyncMock(),
        update_run_analysis=AsyncMock(),
        update_run_preview=AsyncMock(),
        get_processed_trace_ids=AsyncMock(return_value=[]),
        get_last_run_date=AsyncMock(return_value=None),
    )
    pipeline.prompt_service = SimpleNamespace(
        find_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_prompt_from_langfuse=MagicMock(
            return_value=("## INTRO\nCurrent intro\n", SimpleNamespace(version="64"))
        ),
        parse_sections=MagicMock(return_value=_prompt_sections()),
    )
    pipeline.feedback_agent = SimpleNamespace(
        analyze=AsyncMock(
            return_value=FeedbackOutput(
                failure_patterns=[],
                responsible_sections=[],
                severity_ranking=[],
                summary="No evidence available.",
                total_traces_analyzed=0,
                total_low_scores=0,
            )
        )
    )
    pipeline.correction_agent = SimpleNamespace(
        generate_corrections=AsyncMock(
            return_value=CorrectionOutput(
                changes=[
                    PromptChange(
                        change_id="C1",
                        action=ChangeAction.MODIFY,
                        section_name="INTRO",
                        section_header="## INTRO",
                        line_start=1,
                        line_end=2,
                        original_text="Current intro",
                        new_text="Requested intro update.",
                        rationale="Match the requested intro revision.",
                        related_patterns=["requested_change"],
                        priority=1,
                    )
                ],
                summary="Requested intro update.",
                total_lines_affected=2,
                change_scope_percent=5.0,
                warnings=[],
            )
        )
    )
    pipeline.rewriter_agent = SimpleNamespace(
        apply_changes=MagicMock(
            return_value=SimpleNamespace(
                changes_applied=["C1"],
                changes_skipped=[],
                validation_errors=[],
                diff_summary="- Current intro\n+ Requested intro update.",
                updated_prompt="## INTRO\nRequested intro update.\n",
            )
        )
    )
    pipeline._preflight_custom_eval_scoring = AsyncMock()
    pipeline._load_traces_from_eval_batch = AsyncMock()

    result = await PromptOptimizationPipeline.run(
        pipeline,
        OptimizationConfig(
            organization_id="org-1",
            optimization_intent="targeted_revision",
            improvement_request="Make the intro more direct for outbound buyers",
            improvement_focus_summary="opening and first response for outbound buyers",
            unchanged_areas_summary="Keep qualification logic unchanged",
            target_policy_prompt_names=["get_structured_conversation_flow"],
            pause_before_apply=True,
            skip_trace_fetch=True,
        ),
    )

    assert result.status == OptimizationRunStatus.REVIEW
    assert pipeline.trace_fetcher.fetch_traces_with_scores.await_count == 0
    assert pipeline._load_traces_from_eval_batch.await_count == 0
    assert pipeline.feedback_agent.analyze.await_count == 0
    correction_kwargs = pipeline.correction_agent.generate_corrections.await_args.kwargs
    assert correction_kwargs["lightweight_mode"] is True
    feedback = correction_kwargs["feedback"]
    assert feedback.failure_patterns[0].pattern_id == "requested_change"


@pytest.mark.asyncio
async def test_targeted_revision_retries_correction_with_requested_change_feedback():
    pipeline = PromptOptimizationPipeline.__new__(PromptOptimizationPipeline)
    pipeline.trace_fetcher = MagicMock()
    pipeline.ab_test_service = MagicMock()
    pipeline.prompt_uploader = MagicMock()

    pipeline.tracking_service = SimpleNamespace(
        get_organization_name=AsyncMock(return_value="Demo"),
        create_run=AsyncMock(return_value="run-1"),
        update_run_status=AsyncMock(),
        update_run_traces=AsyncMock(),
        update_run_analysis=AsyncMock(),
        update_run_preview=AsyncMock(),
        get_processed_trace_ids=AsyncMock(return_value=[]),
        get_last_run_date=AsyncMock(return_value=None),
    )
    pipeline.prompt_service = SimpleNamespace(
        find_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_prompt_from_langfuse=MagicMock(
            return_value=("## INTRO\nCurrent intro\n", SimpleNamespace(version="64"))
        ),
        parse_sections=MagicMock(return_value=_prompt_sections()),
    )
    pipeline.feedback_agent = SimpleNamespace(analyze=AsyncMock(return_value=_real_feedback()))
    pipeline.correction_agent = SimpleNamespace(
        generate_corrections=AsyncMock(
            side_effect=[
                CorrectionOutput(
                    changes=[],
                    summary="No changes from evidence-first pass",
                    warnings=[],
                ),
                CorrectionOutput(
                    changes=[
                        PromptChange(
                            change_id="C1",
                            action=ChangeAction.MODIFY,
                            section_name="INTRO",
                            section_header="## INTRO",
                            line_start=1,
                            line_end=2,
                            original_text="Current intro",
                            new_text="A shorter, more direct outbound intro.",
                            rationale="Match the requested targeted intro update.",
                            related_patterns=["requested_change"],
                            priority=1,
                        )
                    ],
                    summary="Rewrite the intro to be more direct for outbound buyers.",
                    total_lines_affected=2,
                    change_scope_percent=5.0,
                    warnings=[],
                ),
            ]
        )
    )
    pipeline.rewriter_agent = SimpleNamespace(
        apply_changes=MagicMock(
            return_value=SimpleNamespace(
                changes_applied=["C1"],
                changes_skipped=[],
                validation_errors=[],
                diff_summary="- Current intro\n+ A shorter, more direct outbound intro.",
                updated_prompt="## INTRO\nA shorter, more direct outbound intro.\n",
            )
        )
    )
    pipeline._preflight_custom_eval_scoring = AsyncMock(side_effect=lambda **kwargs: kwargs["fetch_result"])
    pipeline._load_traces_from_eval_batch = AsyncMock(return_value=_low_score_fetch_result())

    result = await PromptOptimizationPipeline.run(
        pipeline,
        OptimizationConfig(
            organization_id="org-1",
            source_eval_batch_id="batch-1",
            optimization_intent="targeted_revision",
            improvement_request="Make the intro more direct for outbound buyers",
            improvement_focus_summary="opening and first response for outbound buyers",
            unchanged_areas_summary="Keep qualification logic unchanged",
            target_policy_prompt_names=["get_structured_conversation_flow"],
            pause_before_apply=True,
            enable_ab_test=True,
        ),
    )

    assert result.status == OptimizationRunStatus.REVIEW
    assert pipeline.correction_agent.generate_corrections.await_count == 2
    second_call = pipeline.correction_agent.generate_corrections.await_args_list[1].kwargs
    assert second_call["optimization_intent"] == "targeted_revision"
    assert second_call["feedback"].failure_patterns[0].pattern_id == "requested_change"
    assert result.correction_output is not None
    assert len(result.correction_output.changes) == 1


@pytest.mark.asyncio
async def test_targeted_revision_persists_analysis_when_no_changes_are_proposed():
    pipeline = PromptOptimizationPipeline.__new__(PromptOptimizationPipeline)
    pipeline.trace_fetcher = MagicMock()
    pipeline.ab_test_service = MagicMock()
    pipeline.prompt_uploader = MagicMock()

    pipeline.tracking_service = SimpleNamespace(
        get_organization_name=AsyncMock(return_value="Demo"),
        create_run=AsyncMock(return_value="run-1"),
        update_run_status=AsyncMock(),
        update_run_traces=AsyncMock(),
        update_run_analysis=AsyncMock(),
        update_run_preview=AsyncMock(),
        get_processed_trace_ids=AsyncMock(return_value=[]),
        get_last_run_date=AsyncMock(return_value=None),
    )
    pipeline.prompt_service = SimpleNamespace(
        find_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_prompt_from_langfuse=MagicMock(
            return_value=("## INTRO\nCurrent intro\n", SimpleNamespace(version="64"))
        ),
        parse_sections=MagicMock(return_value=_prompt_sections()),
    )
    pipeline.feedback_agent = SimpleNamespace(analyze=AsyncMock(return_value=_real_feedback()))
    pipeline.correction_agent = SimpleNamespace(
        generate_corrections=AsyncMock(
            side_effect=[
                CorrectionOutput(
                    changes=[],
                    summary="No changes from evidence-first pass",
                    warnings=["The requested change could not be mapped safely."],
                ),
                CorrectionOutput(
                    changes=[],
                    summary="No changes from requested-change retry",
                    warnings=["No editable wording change could be generated."],
                ),
            ]
        )
    )
    pipeline.rewriter_agent = SimpleNamespace(apply_changes=MagicMock())
    pipeline._preflight_custom_eval_scoring = AsyncMock(side_effect=lambda **kwargs: kwargs["fetch_result"])
    pipeline._load_traces_from_eval_batch = AsyncMock(return_value=_low_score_fetch_result())

    result = await PromptOptimizationPipeline.run(
        pipeline,
        OptimizationConfig(
            organization_id="org-1",
            source_eval_batch_id="batch-1",
            optimization_intent="targeted_revision",
            improvement_request="Make the intro more direct for outbound buyers",
            improvement_focus_summary="opening and first response for outbound buyers",
            unchanged_areas_summary="Keep qualification logic unchanged",
            target_policy_prompt_names=["get_structured_conversation_flow"],
        ),
    )

    assert result.status == OptimizationRunStatus.COMPLETED
    assert pipeline.tracking_service.update_run_analysis.await_count == 1
    kwargs = pipeline.tracking_service.update_run_analysis.await_args.kwargs
    assert kwargs["feedback_output"].failure_patterns[0].pattern_id == "requested_change"
    assert kwargs["correction_output"].summary == "No changes from requested-change retry"
    assert "No changes proposed for targeted revision request" in result.warnings


@pytest.mark.asyncio
async def test_existing_run_id_is_reused_without_creating_duplicate_tracking_rows():
    pipeline = PromptOptimizationPipeline.__new__(PromptOptimizationPipeline)
    pipeline.trace_fetcher = MagicMock()
    pipeline.ab_test_service = MagicMock()
    pipeline.prompt_uploader = MagicMock()

    pipeline.tracking_service = SimpleNamespace(
        get_organization_name=AsyncMock(return_value="Demo"),
        create_run=AsyncMock(return_value="new-run-should-not-be-used"),
        update_run_status=AsyncMock(),
        update_run_traces=AsyncMock(),
        update_run_analysis=AsyncMock(),
        update_run_preview=AsyncMock(),
        get_processed_trace_ids=AsyncMock(return_value=[]),
        get_last_run_date=AsyncMock(return_value=None),
    )
    pipeline.prompt_service = SimpleNamespace(
        find_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_prompt_from_langfuse=MagicMock(
            return_value=("## INTRO\nCurrent intro\n", SimpleNamespace(version="64"))
        ),
        parse_sections=MagicMock(return_value=_prompt_sections()),
    )
    pipeline.feedback_agent = SimpleNamespace(analyze=AsyncMock(return_value=_real_feedback()))
    pipeline.correction_agent = SimpleNamespace(
        generate_corrections=AsyncMock(
            return_value=CorrectionOutput(
                changes=[],
                summary="No changes from requested-change retry",
                warnings=[],
            )
        )
    )
    pipeline.rewriter_agent = SimpleNamespace(apply_changes=MagicMock())
    pipeline._preflight_custom_eval_scoring = AsyncMock(side_effect=lambda **kwargs: kwargs["fetch_result"])
    pipeline._load_traces_from_eval_batch = AsyncMock(return_value=_low_score_fetch_result())

    result = await PromptOptimizationPipeline.run(
        pipeline,
        OptimizationConfig(
            organization_id="org-1",
            source_eval_batch_id="batch-1",
            existing_run_id="run-existing",
        ),
    )

    assert result.run_id == "run-existing"
    pipeline.tracking_service.create_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_metadata_write_failure_after_upload_does_not_fail_optimization(
    monkeypatch,
):
    pipeline = PromptOptimizationPipeline.__new__(PromptOptimizationPipeline)
    pipeline.trace_fetcher = MagicMock()
    pipeline.ab_test_service = SimpleNamespace(
        run_ab_test=AsyncMock(),
        run_ab_test_staging_only=AsyncMock(),
    )
    pipeline.prompt_uploader = SimpleNamespace(
        upload_prompt=AsyncMock(return_value=(True, "77"))
    )

    pipeline.tracking_service = SimpleNamespace(
        get_organization_name=AsyncMock(return_value="Demo"),
        create_run=AsyncMock(return_value="run-1"),
        update_run_status=AsyncMock(),
        update_run_traces=AsyncMock(),
        update_run_analysis=AsyncMock(),
        update_run_preview=AsyncMock(),
        update_run_prompt=AsyncMock(),
        get_processed_trace_ids=AsyncMock(return_value=[]),
        get_last_run_date=AsyncMock(return_value=None),
    )
    pipeline.prompt_service = SimpleNamespace(
        find_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_org_prompt_name=MagicMock(return_value="demo-prompt"),
        get_prompt_from_langfuse=MagicMock(
            return_value=("## INTRO\nCurrent intro\n", SimpleNamespace(version="64"))
        ),
        parse_sections=MagicMock(return_value=_prompt_sections()),
    )
    pipeline.feedback_agent = SimpleNamespace(analyze=AsyncMock(return_value=_real_feedback()))
    pipeline.correction_agent = SimpleNamespace(
        generate_corrections=AsyncMock(
            return_value=CorrectionOutput(
                changes=[
                    PromptChange(
                        change_id="C1",
                        action=ChangeAction.MODIFY,
                        section_name="INTRO",
                        section_header="## INTRO",
                        line_start=1,
                        line_end=2,
                        original_text="Current intro",
                        new_text="A shorter, more direct outbound intro.",
                        rationale="Match the requested targeted intro update.",
                        related_patterns=["requested_change"],
                        priority=1,
                    )
                ],
                summary="Rewrite the intro to be more direct for outbound buyers.",
                total_lines_affected=2,
                change_scope_percent=5.0,
                warnings=[],
            )
        )
    )
    pipeline.rewriter_agent = SimpleNamespace(
        apply_changes=MagicMock(
            return_value=SimpleNamespace(
                changes_applied=["C1"],
                changes_skipped=[],
                validation_errors=[],
                diff_summary="- Current intro\n+ A shorter, more direct outbound intro.",
                updated_prompt="## INTRO\nA shorter, more direct outbound intro.\n",
            )
        )
    )
    pipeline._preflight_custom_eval_scoring = AsyncMock(
        side_effect=lambda **kwargs: kwargs["fetch_result"]
    )
    pipeline._load_traces_from_eval_batch = AsyncMock(
        return_value=_low_score_fetch_result()
    )

    monkeypatch.setattr(
        "services.prompt_version_metadata_service.PromptVersionMetadataService",
        lambda: SimpleNamespace(
            upsert_metadata=AsyncMock(side_effect=RuntimeError("metadata unavailable"))
        ),
    )

    result = await PromptOptimizationPipeline.run(
        pipeline,
        OptimizationConfig(
            organization_id="org-1",
            source_eval_batch_id="batch-1",
            optimization_intent="targeted_revision",
            improvement_request="Make the intro more direct for outbound buyers",
            improvement_focus_summary="opening and first response for outbound buyers",
            unchanged_areas_summary="Keep qualification logic unchanged",
            target_policy_prompt_names=["get_structured_conversation_flow"],
            enable_ab_test=False,
        ),
    )

    assert result.status == OptimizationRunStatus.REVIEW
    assert result.new_prompt_version == "77"
    assert pipeline.tracking_service.update_run_prompt.await_count == 1
    assert pipeline.ab_test_service.run_ab_test.await_count == 0
