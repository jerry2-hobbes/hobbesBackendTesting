"""
A/B Test Service (Orchestrator).

Runs side-by-side experiments comparing the production prompt vs
the latest staging (optimized) prompt across all organization datasets.

Flow:
  1. Discover org datasets in Langfuse
  2. Fetch production + staging prompts
  3. For each dataset, run experiments with both prompt variants
  4. Score generated outputs with active custom evaluators
  5. Aggregate per-evaluator and overall scores
  6. Determine pass / fail / inconclusive
  7. Tag the staging prompt in Langfuse (ab-passed / ab-failed)
  8. Persist results in the prompt_ab_test_runs table
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional, Any

from prompt_optimizer.schemas.ab_test_models import (
    ABTestConfig,
    ABTestResult,
    DatasetInfo,
    ExperimentRunInfo,
    EvaluatorScoreComparison,
    EvaluatorScoreStats,
)
from prompt_optimizer.services.ab_test_tracking import ABTestTrackingService

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers – run blocking Langfuse SDK calls in the async event loop
# ─────────────────────────────────────────────────────────────────────────────

async def _run_sync(fn, *args, **kwargs):
    """Run a synchronous function in a thread executor."""
    return await asyncio.to_thread(fn, *args, **kwargs)


# ─────────────────────────────────────────────────────────────────────────────
# Main Service
# ─────────────────────────────────────────────────────────────────────────────

class ABTestService:
    """Orchestrates A/B test experiment runs and scoring."""

    def __init__(
        self,
        config: Optional[ABTestConfig] = None,
    ):
        self.config = config or ABTestConfig()
        self.tracking = ABTestTrackingService()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run_ab_test(
        self,
        optimization_run_id: str,
        organization_id: str,
        prompt_name: str,
        production_prompt_text: str,
        staging_prompt_text: str,
        production_version: Optional[str] = None,
        staging_version: Optional[str] = None,
        company_name: Optional[str] = None,
        agent_name: Optional[str] = None,
        user_id: Optional[str] = None,
        dataset_names: Optional[list[str]] = None,
    ) -> ABTestResult:
        """
        Execute a full A/B test: experiments → scoring → comparison → tagging.

        Args:
            optimization_run_id: The linked prompt-optimizer run.
            organization_id: Organization UUID.
            prompt_name: The Langfuse prompt name.
            production_prompt_text: Current production prompt body.
            staging_prompt_text: Newly-optimized staging prompt body.
            production_version: Langfuse version string of the production prompt.
            staging_version: Langfuse version string of the staging prompt.
            company_name: Used for transcript generation.
            agent_name: Used for transcript generation.
            user_id: The user who triggered the run.

        Returns:
            ABTestResult with per-evaluator comparisons and verdict.
        """
        started_at = datetime.now(timezone.utc)

        # Create tracking row
        ab_run_id = await self.tracking.create_ab_test_run(
            optimization_run_id=optimization_run_id,
            organization_id=organization_id,
            prompt_name=prompt_name,
            production_version=production_version,
            staging_version=staging_version,
            user_id=user_id,
        )

        result = ABTestResult(
            ab_test_run_id=ab_run_id or "unknown",
            optimization_run_id=optimization_run_id,
            organization_id=organization_id,
            prompt_name=prompt_name,
            production_version=production_version,
            staging_version=staging_version,
            status="running",
            started_at=started_at,
        )

        try:
            # ── 1. Discover org datasets ──────────────────────────────
            if dataset_names:
                # Use explicitly provided dataset names instead of discovering all
                datasets = [
                    DatasetInfo(dataset_name=n, item_count=0)
                    for n in dataset_names
                ]
            else:
                datasets = await self._find_org_datasets(organization_id)
            if not datasets:
                raise RuntimeError(
                    f"No datasets found for organization {organization_id}"
                )

            result.datasets_used = datasets
            if ab_run_id:
                await self.tracking.update_datasets(
                    ab_run_id,
                    [d.model_dump() for d in datasets],
                )

            logger.info(
                f"AB test {ab_run_id}: found {len(datasets)} dataset(s) — "
                + ", ".join(d.dataset_name for d in datasets)
            )

            # ── 2. Run experiments for BOTH variants ──────────────────
            prod_runs, staging_runs = await self._run_experiments(
                datasets=datasets,
                production_prompt=production_prompt_text,
                staging_prompt=staging_prompt_text,
                prompt_name=prompt_name,
                production_version=production_version,
                staging_version=staging_version,
                company_name=company_name or "the platform",
                agent_name=agent_name or "the agent",
                organization_id=organization_id,
            )

            # Persist experiment run references
            if ab_run_id:
                await self.tracking.update_experiment_runs(
                    ab_run_id,
                    [r.model_dump(exclude={"item_results"}) for r in prod_runs],
                    [r.model_dump(exclude={"item_results"}) for r in staging_runs],
                )

            # ── 3. Run custom evaluator scores ────────────────────────
            if ab_run_id:
                await self.tracking.update_status(ab_run_id, "scoring")
            result.status = "scoring"

            prod_scores = await self._collect_scores(
                prod_runs,
                datasets,
                organization_id=organization_id,
            )
            staging_scores = await self._collect_scores(
                staging_runs,
                datasets,
                organization_id=organization_id,
            )

            # ── 4. Aggregate & compare ────────────────────────────────
            if ab_run_id:
                await self.tracking.update_status(ab_run_id, "comparing")
            result.status = "comparing"

            comparisons, prod_avg, staging_avg = self._compare_scores(
                prod_scores, staging_scores
            )
            result.per_evaluator = comparisons
            result.production_overall_avg = prod_avg
            result.staging_overall_avg = staging_avg

            # ── 5. Determine verdict ──────────────────────────────────
            verdict = self._determine_verdict(prod_avg, staging_avg)
            result.result = verdict

            # ── 6. Tag prompt in Langfuse ─────────────────────────────
            await self._tag_prompt(prompt_name, staging_version, verdict)

            # ── 7. Persist final result ───────────────────────────────
            result.status = "completed"
            result.completed_at = datetime.now(timezone.utc)

            if ab_run_id:
                await self.tracking.update_scores_and_result(
                    run_id=ab_run_id,
                    production_scores={
                        k: v.model_dump() for k, v in prod_scores.items()
                    },
                    staging_scores={
                        k: v.model_dump() for k, v in staging_scores.items()
                    },
                    production_overall_avg=prod_avg,
                    staging_overall_avg=staging_avg,
                    result=verdict,
                )

            prod_display = f"{prod_avg:.4f}" if prod_avg is not None else "N/A"
            stg_display = f"{staging_avg:.4f}" if staging_avg is not None else "N/A"
            logger.info(
                f"AB test {ab_run_id} completed: "
                f"prod_avg={prod_display}, staging_avg={stg_display}, "
                f"verdict={verdict}"
            )
            return result

        except Exception as exc:
            logger.error(f"AB test failed: {exc}", exc_info=True)
            result.status = "failed"
            result.error_message = str(exc)
            result.completed_at = datetime.now(timezone.utc)
            if ab_run_id:
                await self.tracking.update_status(
                    ab_run_id, "failed", error_message=str(exc)
                )
            return result

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _load_production_scores_from_batch(
        self,
        batch_id: str,
    ) -> tuple[dict[str, EvaluatorScoreStats], list[DatasetInfo], list[dict]]:
        """
        Load pre-computed production scores from an eval simulation batch.

        Queries eval_runs (for dataset mapping) and eval_run_items (for scores)
        belonging to the batch.  Scores in eval_run_items are on a 0-100 scale
        and are kept as-is (the A/B test comparison works on that scale).

        Returns:
            (evaluator_score_stats, dataset_infos)
        """
        from prompt_optimizer.services.tracking_service import TrackingService

        ts = TrackingService()
        pool = await ts._get_pool()
        if not pool:
            raise RuntimeError("Database connection unavailable for batch score loading")

        async with pool.acquire() as conn:
            # Get batch metadata for dataset names
            batch_row = await conn.fetchrow(
                "SELECT dataset_names, organization_id FROM eval_simulation_batches WHERE id = $1",
                batch_id,
            )
            if not batch_row:
                raise RuntimeError(f"Eval batch {batch_id} not found")

            dataset_names = batch_row["dataset_names"] or []
            # asyncpg with statement_cache_size=0 returns JSONB as a raw
            # string; parse it into a Python list when necessary.
            if isinstance(dataset_names, str):
                import json as _json
                dataset_names = _json.loads(dataset_names)

            # Get runs and their items
            # Items may have status 'scored' or 'completed' depending on
            # whether scoring was the last step or the run continued.
            items = await conn.fetch(
                """
                SELECT ri.scores
                FROM eval_run_items ri
                JOIN eval_runs er ON er.id = ri.run_id
                WHERE er.batch_id = $1
                  AND ri.status IN ('scored', 'completed')
                  AND ri.scores IS NOT NULL
                """,
                batch_id,
            )

            # Load production run info for tracking (run IDs, trace IDs, etc.)
            prod_run_rows = await conn.fetch(
                """
                SELECT
                    er.id         AS run_id,
                    er.metadata->>'dataset_name' AS dataset_name,
                    er.langfuse_run_id,
                    COALESCE(
                        json_agg(COALESCE(ri.langfuse_trace_id, ri.trace_id))
                            FILTER (WHERE COALESCE(ri.langfuse_trace_id, ri.trace_id) IS NOT NULL),
                        '[]'::json
                    ) AS trace_ids
                FROM eval_runs er
                LEFT JOIN eval_run_items ri ON ri.run_id = er.id
                WHERE er.batch_id = $1
                GROUP BY er.id
                """,
                batch_id,
            )

        # Build production run info dicts matching ExperimentRunInfo shape
        prod_run_infos: list[dict] = []
        for row in prod_run_rows:
            tids = row["trace_ids"]
            if isinstance(tids, str):
                import json as _json3
                tids = _json3.loads(tids)
            prod_run_infos.append({
                "dataset_name": row["dataset_name"] or "unknown",
                "langfuse_run_name": row["langfuse_run_id"] or "",
                "eval_run_id": str(row["run_id"]),
                "trace_ids": [str(t) for t in tids] if tids else [],
            })

        # Aggregate per-evaluator scores (on 0-100 scale, matching _collect_scores)
        score_buckets: dict[str, list[float]] = {}
        for item in items:
            raw_scores = item["scores"]
            # asyncpg with statement_cache_size=0 returns JSONB as a string
            if isinstance(raw_scores, str):
                import json as _json2
                raw_scores = _json2.loads(raw_scores)
            if not isinstance(raw_scores, dict):
                continue
            for evaluator_name, score_data in raw_scores.items():
                if not isinstance(score_data, dict):
                    continue
                val = score_data.get("score")
                if val is None:
                    continue
                fval = float(val)
                if fval < 0 or fval > 100:
                    continue
                score_buckets.setdefault(evaluator_name, []).append(fval)

        prod_scores: dict[str, EvaluatorScoreStats] = {}
        for name, values in score_buckets.items():
            prod_scores[name] = EvaluatorScoreStats(
                avg_score=sum(values) / len(values) if values else 0.0,
                trace_count=len(values),
            )

        # Build DatasetInfo list for staging experiments
        datasets: list[DatasetInfo] = []
        for ds_name in dataset_names:
            datasets.append(DatasetInfo(dataset_name=ds_name, item_count=0))

        return prod_scores, datasets, prod_run_infos

    async def run_ab_test_staging_only(
        self,
        optimization_run_id: str,
        organization_id: str,
        prompt_name: str,
        staging_prompt_text: str,
        staging_version: Optional[str] = None,
        production_version: Optional[str] = None,
        source_eval_batch_id: Optional[str] = None,
        company_name: Optional[str] = None,
        agent_name: Optional[str] = None,
        user_id: Optional[str] = None,
        dataset_names: Optional[list[str]] = None,
    ) -> ABTestResult:
        """
        Run a staging-only A/B test.

        Production scores are loaded from the eval simulation batch
        (already computed during the evaluation run).  Only the staging
        prompt is executed against the same datasets and then compared.

        Args:
            optimization_run_id: Linked prompt-optimizer run.
            organization_id: Organization UUID.
            prompt_name: Langfuse prompt name.
            staging_prompt_text: Newly-optimized staging prompt body.
            staging_version: Langfuse version string of the staging prompt.
            source_eval_batch_id: UUID of the eval_simulation_batches row.
            company_name: Used for transcript generation.
            agent_name: Used for transcript generation.
            user_id: The user who triggered the run.

        Returns:
            ABTestResult with per-evaluator comparisons and verdict.
        """
        started_at = datetime.now(timezone.utc)

        ab_run_id = await self.tracking.create_ab_test_run(
            optimization_run_id=optimization_run_id,
            organization_id=organization_id,
            prompt_name=prompt_name,
            production_version=production_version or "eval-batch",
            staging_version=staging_version,
            user_id=user_id,
        )

        result = ABTestResult(
            ab_test_run_id=ab_run_id or "unknown",
            optimization_run_id=optimization_run_id,
            organization_id=organization_id,
            prompt_name=prompt_name,
            production_version=production_version or "eval-batch",
            staging_version=staging_version,
            status="running",
            started_at=started_at,
        )

        try:
            # ── 1. Load production scores from eval batch ─────────────
            if not source_eval_batch_id:
                raise RuntimeError("source_eval_batch_id is required for staging-only A/B test")

            prod_scores, batch_datasets, prod_run_infos = await self._load_production_scores_from_batch(
                source_eval_batch_id
            )

            # If explicit dataset_names provided, filter to only those datasets
            if dataset_names:
                allowed = set(dataset_names)
                datasets = [d for d in batch_datasets if d.dataset_name in allowed]
                if not datasets:
                    # Fallback: use the provided names even if not found in batch
                    datasets = [
                        DatasetInfo(dataset_name=n, item_count=0)
                        for n in dataset_names
                    ]
            else:
                datasets = batch_datasets

            if not datasets:
                raise RuntimeError(
                    f"No datasets found in eval batch {source_eval_batch_id}"
                )

            # Enrich DatasetInfo item counts from Langfuse
            from evaluators.langfuse_evaluator_service import get_dataset
            for ds in datasets:
                try:
                    ds_obj = await _run_sync(get_dataset, ds.dataset_name)
                    if ds_obj and hasattr(ds_obj, "items"):
                        ds.item_count = len(ds_obj.items)
                except Exception:
                    pass

            result.datasets_used = datasets
            if ab_run_id:
                await self.tracking.update_datasets(
                    ab_run_id,
                    [d.model_dump() for d in datasets],
                )

            logger.info(
                f"Staging-only AB test {ab_run_id}: "
                f"{len(datasets)} dataset(s), "
                f"{len(prod_scores)} evaluator(s) from eval batch"
            )

            # ── 2. Run staging experiments in parallel ────────────────
            _EXPERIMENT_CONCURRENCY = 3
            sem = asyncio.Semaphore(_EXPERIMENT_CONCURRENCY)

            async def _run_guarded(**kwargs) -> ExperimentRunInfo:
                async with sem:
                    return await self._run_single_experiment(**kwargs)

            staging_tasks = [
                _run_guarded(
                    dataset_name=ds.dataset_name,
                    prompt_text=staging_prompt_text,
                    variant_label="staging",
                    prompt_name=prompt_name,
                    prompt_version=staging_version,
                    company_name=company_name or "the platform",
                    agent_name=agent_name or "the agent",
                    organization_id=organization_id,
                )
                for ds in datasets
            ]
            staging_runs = list(await asyncio.gather(*staging_tasks))

            if ab_run_id:
                await self.tracking.update_experiment_runs(
                    ab_run_id,
                    prod_run_infos,  # Production runs from eval batch
                    [r.model_dump(exclude={"item_results"}) for r in staging_runs],
                )

            # ── 3. Collect staging scores ─────────────────────────────
            if ab_run_id:
                await self.tracking.update_status(ab_run_id, "scoring")
            result.status = "scoring"

            staging_scores = await self._collect_scores(
                staging_runs,
                datasets,
                organization_id=organization_id,
            )

            # ── 4. Compare ────────────────────────────────────────────
            if ab_run_id:
                await self.tracking.update_status(ab_run_id, "comparing")
            result.status = "comparing"

            comparisons, prod_avg, staging_avg = self._compare_scores(
                prod_scores, staging_scores
            )
            result.per_evaluator = comparisons
            result.production_overall_avg = prod_avg
            result.staging_overall_avg = staging_avg

            # ── 5. Verdict ────────────────────────────────────────────
            verdict = self._determine_verdict(prod_avg, staging_avg)
            result.result = verdict

            # ── 6. Tag prompt ─────────────────────────────────────────
            await self._tag_prompt(prompt_name, staging_version, verdict)

            # ── 7. Persist ────────────────────────────────────────────
            result.status = "completed"
            result.completed_at = datetime.now(timezone.utc)

            if ab_run_id:
                await self.tracking.update_scores_and_result(
                    run_id=ab_run_id,
                    production_scores={
                        k: v.model_dump() for k, v in prod_scores.items()
                    },
                    staging_scores={
                        k: v.model_dump() for k, v in staging_scores.items()
                    },
                    production_overall_avg=prod_avg,
                    staging_overall_avg=staging_avg,
                    result=verdict,
                )

            prod_display = f"{prod_avg:.4f}" if prod_avg is not None else "N/A"
            stg_display = f"{staging_avg:.4f}" if staging_avg is not None else "N/A"
            logger.info(
                f"Staging-only AB test {ab_run_id} completed: "
                f"prod_avg={prod_display} (from batch), staging_avg={stg_display}, "
                f"verdict={verdict}"
            )
            return result

        except Exception as exc:
            logger.error(f"Staging-only AB test failed: {exc}", exc_info=True)
            result.status = "failed"
            result.error_message = str(exc)
            result.completed_at = datetime.now(timezone.utc)
            if ab_run_id:
                await self.tracking.update_status(
                    ab_run_id, "failed", error_message=str(exc)
                )
            return result

    async def _find_org_datasets(
        self, organization_id: str
    ) -> list[DatasetInfo]:
        """
        List Langfuse datasets that belong to the given organization.

        Filtering is done by checking dataset metadata for `organization_id`.
        """
        from evaluators.langfuse_evaluator_service import list_datasets, get_dataset

        all_datasets = await _run_sync(list_datasets)

        org_datasets: list[DatasetInfo] = []
        for ds in all_datasets:
            meta = ds.get("metadata") or {}
            if meta.get("organization_id") == organization_id:
                org_datasets.append(
                    DatasetInfo(dataset_name=ds["name"], item_count=0)
                )

        return org_datasets

    async def _run_experiments(
        self,
        datasets: list[DatasetInfo],
        production_prompt: str,
        staging_prompt: str,
        prompt_name: str,
        production_version: Optional[str],
        staging_version: Optional[str],
        company_name: str,
        agent_name: str,
        organization_id: Optional[str] = None,
    ) -> tuple[list[ExperimentRunInfo], list[ExperimentRunInfo]]:
        """
        For each dataset, run one experiment with the production prompt
        and one with the staging prompt — all in parallel.

        A semaphore limits concurrency to avoid overwhelming the LLM API
        (max 5 concurrent experiment runs).  Each individual
        run_experiment call already limits internal concurrency via
        max_concurrency=4, so 5 × 4 = 20 total concurrent OpenAI calls.

        Returns (production_runs, staging_runs).
        """
        # Semaphore: max 5 concurrent experiment runs.
        # 5 runs × 4 internal concurrency = 20 concurrent OpenAI calls.
        _EXPERIMENT_CONCURRENCY = 5
        sem = asyncio.Semaphore(_EXPERIMENT_CONCURRENCY)

        async def _run_guarded(**kwargs) -> ExperimentRunInfo:
            async with sem:
                return await self._run_single_experiment(**kwargs)

        # Build all tasks: prod + staging for each dataset
        prod_tasks = []
        staging_tasks = []
        for ds in datasets:
            logger.info(
                f"Scheduling experiment pair on dataset '{ds.dataset_name}' "
                f"({ds.item_count} items)"
            )
            common = dict(
                prompt_name=prompt_name,
                company_name=company_name,
                agent_name=agent_name,
                organization_id=organization_id,
            )
            prod_tasks.append(_run_guarded(
                dataset_name=ds.dataset_name,
                prompt_text=production_prompt,
                variant_label="production",
                prompt_version=production_version,
                **common,
            ))
            staging_tasks.append(_run_guarded(
                dataset_name=ds.dataset_name,
                prompt_text=staging_prompt,
                variant_label="staging",
                prompt_version=staging_version,
                **common,
            ))

        # Run all experiments concurrently (semaphore-bounded)
        all_results = await asyncio.gather(
            *prod_tasks, *staging_tasks,
        )

        n = len(datasets)
        prod_runs = list(all_results[:n])
        staging_runs = list(all_results[n:])

        return prod_runs, staging_runs

    async def _run_single_experiment(
        self,
        dataset_name: str,
        prompt_text: str,
        variant_label: str,
        prompt_name: str,
        prompt_version: Optional[str],
        company_name: str,
        agent_name: str,
        organization_id: Optional[str] = None,
    ) -> ExperimentRunInfo:
        """
        Run a single experiment (one prompt variant × one dataset).
        """
        from evaluators.langfuse_evaluator_service import run_experiment
        from evaluators.transcript_generator import (
            create_experiment_task,
            TranscriptConfig,
        )

        transcript_config = TranscriptConfig(
            max_turns=self.config.max_turns,
        )

        task_fn = create_experiment_task(
            sales_agent_prompt=prompt_text,
            config=transcript_config,
            agent_name=agent_name,
            company_name=company_name,
            organization_id=organization_id,
        )

        experiment_name = f"ab-{variant_label}-{prompt_name}"

        metadata = {
            "ab_test": True,
            "variant": variant_label,
            "prompt_name": prompt_name,
            "prompt_version": prompt_version,
            "organization_id": organization_id,
        }

        # run_experiment is synchronous → offload to thread. Evaluators are
        # deliberately empty; scoring is handled by custom evaluators below.
        exp_result = await _run_sync(
            run_experiment,
            dataset_name,
            experiment_name,
            task_fn,
            [],
            [],
            self.config.max_concurrency,
            metadata,
        )

        if not exp_result:
            raise RuntimeError(
                f"Experiment '{experiment_name}' on '{dataset_name}' returned None"
            )

        return ExperimentRunInfo(
            dataset_name=dataset_name,
            langfuse_run_name=exp_result.get("run_name", "unknown"),
            eval_run_id=exp_result.get("dataset_run_id"),
            trace_ids=exp_result.get("trace_ids", []),
            item_results=exp_result.get("item_results", []),
        )

    async def _collect_scores(
        self,
        runs: list[ExperimentRunInfo],
        datasets: list[DatasetInfo],
        *,
        organization_id: Optional[str] = None,
    ) -> dict[str, EvaluatorScoreStats]:
        """
        Score experiment outputs with active custom evaluators and aggregate
        per-evaluator averages. Langfuse-hosted/default evaluator scores are
        intentionally ignored.

        Returns {evaluator_name: EvaluatorScoreStats}.
        """
        _ = datasets
        if not organization_id:
            logger.warning("Cannot collect custom A/B scores without organization_id")
            return {}

        try:
            from db.database_service import database_service
            from evals.custom_eval_service import CustomEvalService

            session_factory = database_service.database.get_session_factory()
        except Exception as exc:
            logger.warning("Cannot initialize custom A/B scoring session: %s", exc)
            return {}

        item_jobs: list[tuple[ExperimentRunInfo, dict[str, Any]]] = []
        for run_info in runs:
            for item in run_info.item_results or []:
                item_jobs.append((run_info, item))

        if not item_jobs:
            logger.warning("No experiment item outputs available for custom A/B scoring")
            return {}

        async with session_factory() as session:
            custom_eval_service = CustomEvalService(session)

            async def _score_item(
                run_info: ExperimentRunInfo,
                item: dict[str, Any],
            ) -> list[dict[str, Any]]:
                output_text = item.get("output") or ""
                input_vars = item.get("input") if isinstance(item.get("input"), dict) else {}
                if not output_text:
                    logger.warning(
                        "Skipping custom A/B score for run '%s' item with empty output",
                        run_info.langfuse_run_name,
                    )
                    return []
                return await custom_eval_service.evaluate_trace_with_active_evaluators(
                    organization_id=organization_id,
                    output_text=output_text,
                    input_vars=input_vars,
                )

            all_score_lists = []
            for run_info, item in item_jobs:
                try:
                    all_score_lists.append(await _score_item(run_info, item))
                except Exception as exc:
                    all_score_lists.append(exc)

        score_buckets: dict[str, list[float]] = {}
        for result in all_score_lists:
            if isinstance(result, Exception):
                logger.error("Custom A/B scoring failed: %s", result)
                continue
            for score in result:
                criterion_key = score.get("criterion_key")
                value = score.get("score_value")
                if not criterion_key or value is None:
                    continue
                val = float(value)
                if val < 0 or val > 100:
                    logger.warning(
                        "Skipping out-of-range custom A/B score: %s=%s",
                        criterion_key,
                        val,
                    )
                    continue
                score_buckets.setdefault(f"custom::{criterion_key}", []).append(val)

        # Aggregate
        aggregated: dict[str, EvaluatorScoreStats] = {}
        for name, values in score_buckets.items():
            aggregated[name] = EvaluatorScoreStats(
                avg_score=sum(values) / len(values) if values else 0.0,
                trace_count=len(values),
            )

        return aggregated

    def _compare_scores(
        self,
        prod_scores: dict[str, EvaluatorScoreStats],
        staging_scores: dict[str, EvaluatorScoreStats],
    ) -> tuple[list[EvaluatorScoreComparison], Optional[float], Optional[float]]:
        """
        Build per-evaluator comparisons and compute overall averages.
        """
        all_evaluator_names = sorted(
            set(prod_scores.keys()) | set(staging_scores.keys())
        )

        comparisons: list[EvaluatorScoreComparison] = []
        prod_avgs: list[float] = []
        staging_avgs: list[float] = []

        for name in all_evaluator_names:
            p_stat = prod_scores.get(name)
            s_stat = staging_scores.get(name)
            p_avg = p_stat.avg_score if p_stat else 0.0
            s_avg = s_stat.avg_score if s_stat else 0.0
            delta = s_avg - p_avg
            delta_pct = (delta / p_avg * 100) if p_avg else 0.0

            comparisons.append(
                EvaluatorScoreComparison(
                    evaluator_name=name,
                    production_avg=round(p_avg, 4),
                    staging_avg=round(s_avg, 4),
                    delta=round(delta, 4),
                    delta_pct=round(delta_pct, 2),
                    production_trace_count=p_stat.trace_count if p_stat else 0,
                    staging_trace_count=s_stat.trace_count if s_stat else 0,
                )
            )
            if p_stat:
                prod_avgs.append(p_avg)
            if s_stat:
                staging_avgs.append(s_avg)

        overall_prod = (
            round(sum(prod_avgs) / len(prod_avgs), 4) if prod_avgs else None
        )
        overall_staging = (
            round(sum(staging_avgs) / len(staging_avgs), 4) if staging_avgs else None
        )

        return comparisons, overall_prod, overall_staging

    def _determine_verdict(
        self,
        prod_avg: Optional[float],
        staging_avg: Optional[float],
    ) -> str:
        """Return 'passed', 'failed', or 'inconclusive'."""
        if prod_avg is None or staging_avg is None:
            return "inconclusive"

        delta = staging_avg - prod_avg
        if abs(delta) <= self.config.inconclusive_threshold:
            return "inconclusive"
        return "passed" if delta >= 0 else "failed"

    async def _tag_prompt(
        self,
        prompt_name: str,
        staging_version: Optional[str],
        verdict: str,
    ) -> None:
        """
        Add an ab-passed / ab-failed / ab-inconclusive label to the existing
        staging prompt version in Langfuse.

        Uses a read-modify-write approach to preserve any existing labels
        on the version (e.g., 'staging', 'opt-run-xxx').
        """
        if not staging_version:
            logger.warning("No staging_version — skipping Langfuse label update")
            return

        tag = f"ab-{verdict}" if verdict in ("passed", "failed") else "ab-inconclusive"

        try:
            from services.langfuse_service import _get_langfuse

            langfuse = _get_langfuse()
            if not langfuse:
                logger.warning("Langfuse client unavailable — cannot tag prompt")
                return

            if not hasattr(langfuse, "update_prompt"):
                logger.warning("Langfuse client lacks update_prompt — cannot tag")
                return

            # Read existing labels so we don't accidentally strip them
            existing_labels: list[str] = []
            try:
                prompt_obj = langfuse.get_prompt(
                    prompt_name, version=int(staging_version)
                )
                existing_labels = list(getattr(prompt_obj, "labels", []) or [])
            except Exception as read_exc:
                logger.warning(
                    f"Could not read existing labels for '{prompt_name}' "
                    f"v{staging_version}: {read_exc} — will set only [staging, {tag}]"
                )
                existing_labels = ["staging"]

            # Remove any previous ab-* labels and 'latest' (Langfuse auto-manages it),
            # then append the new tag
            new_labels = [
                lbl for lbl in existing_labels
                if not lbl.startswith("ab-") and lbl != "latest"
            ]
            if tag not in new_labels:
                new_labels.append(tag)

            langfuse.update_prompt(
                name=prompt_name,
                version=int(staging_version),
                new_labels=new_labels,
            )
            logger.info(
                f"Tagged prompt '{prompt_name}' v{staging_version} "
                f"with labels {new_labels}"
            )

        except Exception as exc:
            logger.error(f"Failed to tag prompt in Langfuse: {exc}")
