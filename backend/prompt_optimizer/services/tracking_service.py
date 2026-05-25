"""
Tracking Service.

Manages optimization run history in PostgreSQL using asyncpg.
Uses direct asyncpg connection to avoid Supabase load balancer issues.
"""

import json
import logging
import os
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

import asyncpg

from prompt_optimizer.schemas.models import (
    OptimizationConfig,
    OptimizationResult,
    OptimizationRunStatus,
    FeedbackOutput,
    CorrectionOutput,
)

logger = logging.getLogger(__name__)


class TrackingService:
    """
    Manages optimization run tracking in PostgreSQL.
    
    Uses asyncpg direct connection to avoid Supabase load balancer issues.
    
    Features:
    - Create and update optimization runs
    - Get last run date for incremental fetching
    - Store processed trace IDs
    - Track proposed changes and results
    """
    
    def __init__(self):
        """Initialize the tracking service."""
        self._pool: Optional[asyncpg.Pool] = None
    
    async def _get_pool(self) -> Optional[asyncpg.Pool]:
        """Get or create connection pool."""
        if self._pool is not None:
            return self._pool
        
        try:
            host = os.getenv("SUPABASE_DB_HOST")
            user = os.getenv("SUPABASE_DB_USER")
            password = os.getenv("SUPABASE_DB_PASSWORD")
            port = int(os.getenv("SUPABASE_DB_PORT", "6543"))
            database = os.getenv("SUPABASE_DB_NAME", "postgres")
            
            if not all([host, user, password]):
                logger.warning("Database credentials not configured")
                return None
            
            self._pool = await asyncpg.create_pool(
                host=host,
                user=user,
                password=password,
                port=port,
                database=database,
                min_size=1,
                max_size=5,
                statement_cache_size=0,  # Required for transaction pooling
            )
            logger.info("Database connection pool created")
            return self._pool
            
        except Exception as e:
            logger.error(f"Failed to create database pool: {e}")
            return None
    
    async def close(self):
        """Close the connection pool."""
        if self._pool:
            await self._pool.close()
            self._pool = None
    
    async def get_organization_name(self, organization_id: str) -> Optional[str]:
        """
        Get the organization name from the database.
        
        Args:
            organization_id: Organization UUID
            
        Returns:
            Organization name (lowercased) or None if not found
        """
        pool = await self._get_pool()
        if not pool:
            return None
        
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT name FROM organizations WHERE id = $1 LIMIT 1",
                    organization_id
                )
                if row and row["name"]:
                    return row["name"].lower().strip()
            return None
            
        except Exception as e:
            logger.error(f"Failed to get organization name: {e}")
            return None
    
    async def get_last_run_date(
        self,
        organization_id: str,
        prompt_name: Optional[str] = None,
    ) -> Optional[datetime]:
        """
        Get the last successful run date for an organization.
        
        Args:
            organization_id: Organization UUID
            prompt_name: Optional prompt name filter
            
        Returns:
            Last trace date from the most recent successful run, or None
        """
        pool = await self._get_pool()
        if not pool:
            return None
        
        try:
            async with pool.acquire() as conn:
                if prompt_name:
                    row = await conn.fetchrow(
                        """
                        SELECT last_trace_date FROM prompt_optimization_runs 
                        WHERE organization_id = $1 AND status IN ('completed', 'ab_passed') AND prompt_name = $2
                        ORDER BY created_at DESC LIMIT 1
                        """,
                        organization_id, prompt_name
                    )
                else:
                    row = await conn.fetchrow(
                        """
                        SELECT last_trace_date FROM prompt_optimization_runs 
                        WHERE organization_id = $1 AND status IN ('completed', 'ab_passed')
                        ORDER BY created_at DESC LIMIT 1
                        """,
                        organization_id
                    )
                
                if row and row["last_trace_date"]:
                    return row["last_trace_date"]
            
            return None
            
        except Exception as e:
            logger.error(f"Failed to get last run date: {e}")
            return None

    async def get_processed_trace_ids(
        self,
        organization_id: str,
        prompt_name: Optional[str] = None,
        limit_runs: int = 200,
    ) -> set[str]:
        """
        Get trace IDs that were already processed by previous optimizer runs.

        This is used to bias subsequent runs toward fresher traces.
        """
        pool = await self._get_pool()
        if not pool:
            return set()

        try:
            async with pool.acquire() as conn:
                if prompt_name:
                    rows = await conn.fetch(
                        """
                        SELECT trace_ids_processed
                        FROM prompt_optimization_runs
                        WHERE organization_id = $1
                          AND prompt_name = $2
                          AND status IN ('completed', 'ab_passed')
                        ORDER BY created_at DESC
                        LIMIT $3
                        """,
                        organization_id,
                        prompt_name,
                        limit_runs,
                    )
                else:
                    rows = await conn.fetch(
                        """
                        SELECT trace_ids_processed
                        FROM prompt_optimization_runs
                        WHERE organization_id = $1
                          AND status IN ('completed', 'ab_passed')
                        ORDER BY created_at DESC
                        LIMIT $2
                        """,
                        organization_id,
                        limit_runs,
                    )

            trace_ids: set[str] = set()
            for row in rows:
                value = row.get("trace_ids_processed")
                if not value:
                    continue
                if isinstance(value, str):
                    try:
                        value = json.loads(value)
                    except Exception:
                        continue
                if isinstance(value, list):
                    for item in value:
                        if item:
                            trace_ids.add(str(item))
            return trace_ids

        except Exception as e:
            logger.error(f"Failed to get processed trace IDs: {e}")
            return set()
    
    async def create_run(
        self,
        organization_id: str,
        prompt_name: str,
        config: OptimizationConfig,
        user_id: Optional[str] = None,
    ) -> Optional[str]:
        """
        Create a new optimization run record.
        
        Args:
            organization_id: Organization UUID
            prompt_name: Prompt being optimized
            config: Optimization configuration
            user_id: Optional user who triggered the run
            
        Returns:
            Run ID (UUID string) or None
        """
        pool = await self._get_pool()
        if not pool:
            return None
        
        try:
            run_id = str(uuid4())
            config_json = json.dumps(config.model_dump(mode="json"))
            
            async with pool.acquire() as conn:
                if user_id:
                    await conn.execute(
                        """
                        INSERT INTO prompt_optimization_runs 
                        (id, organization_id, prompt_name, status, run_started_at, config, created_by_user_id)
                        VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7)
                        """,
                        run_id, organization_id, prompt_name, 
                        OptimizationRunStatus.PENDING.value,
                        datetime.now(timezone.utc),
                        config_json, user_id
                    )
                else:
                    await conn.execute(
                        """
                        INSERT INTO prompt_optimization_runs 
                        (id, organization_id, prompt_name, status, run_started_at, config)
                        VALUES ($1, $2, $3, $4, $5, $6::jsonb)
                        """,
                        run_id, organization_id, prompt_name,
                        OptimizationRunStatus.PENDING.value,
                        datetime.now(timezone.utc),
                        config_json
                    )
            
            logger.info(f"Created optimization run {run_id}")
            return run_id
            
        except Exception as e:
            logger.error(f"Failed to create optimization run: {e}")
            return None
    
    async def update_run_status(
        self,
        run_id: str,
        status: OptimizationRunStatus,
        error_message: Optional[str] = None,
    ) -> bool:
        """
        Update the status of an optimization run.
        
        Args:
            run_id: Run UUID
            status: New status
            error_message: Optional error message if failed
            
        Returns:
            True if updated successfully
        """
        pool = await self._get_pool()
        if not pool:
            return False
        
        try:
            now = datetime.now(timezone.utc)
            
            async with pool.acquire() as conn:
                if status == OptimizationRunStatus.RUNNING:
                    await conn.execute(
                        "UPDATE prompt_optimization_runs SET status = $1, run_started_at = $2 WHERE id = $3",
                        status.value, now, run_id
                    )
                elif status in (OptimizationRunStatus.COMPLETED, OptimizationRunStatus.FAILED, OptimizationRunStatus.REVIEW):
                    if error_message:
                        await conn.execute(
                            "UPDATE prompt_optimization_runs SET status = $1, run_completed_at = $2, error_message = $3 WHERE id = $4",
                            status.value, now, error_message, run_id
                        )
                    else:
                        await conn.execute(
                            "UPDATE prompt_optimization_runs SET status = $1, run_completed_at = $2 WHERE id = $3",
                            status.value, now, run_id
                        )
                else:
                    await conn.execute(
                        "UPDATE prompt_optimization_runs SET status = $1 WHERE id = $2",
                        status.value, run_id
                    )
            
            return True
            
        except Exception as e:
            logger.error(f"Failed to update run status: {e}")
            return False
    
    async def update_run_traces(
        self,
        run_id: str,
        trace_count: int,
        low_score_count: int,
        trace_ids: list[str],
        last_trace_date: datetime,
        evaluators_analyzed: dict,
    ) -> bool:
        """
        Update run with trace analysis results.
        
        Args:
            run_id: Run UUID
            trace_count: Total traces fetched
            low_score_count: Traces with low scores
            trace_ids: List of processed trace IDs
            last_trace_date: Latest trace date processed
            evaluators_analyzed: Evaluator stats
            
        Returns:
            True if updated successfully
        """
        pool = await self._get_pool()
        if not pool:
            return False
        
        try:
            trace_ids_json = json.dumps(trace_ids)
            # Serialize EvaluatorStats Pydantic models to plain dicts for JSON storage
            evaluators_serializable = {
                k: v.model_dump() if hasattr(v, "model_dump") else v
                for k, v in evaluators_analyzed.items()
            }
            evaluators_json = json.dumps(evaluators_serializable)
            
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE prompt_optimization_runs 
                    SET trace_count = $1, low_score_count = $2, trace_ids_processed = $3::jsonb,
                        last_trace_date = $4, evaluators_analyzed = $5::jsonb
                    WHERE id = $6
                    """,
                    trace_count, low_score_count, trace_ids_json,
                    last_trace_date, evaluators_json, run_id
                )
            
            return True
            
        except Exception as e:
            logger.error(f"Failed to update run traces: {e}")
            return False
    
    async def update_run_analysis(
        self,
        run_id: str,
        feedback_output: Optional[FeedbackOutput] = None,
        correction_output: Optional[CorrectionOutput] = None,
    ) -> bool:
        """
        Update run with agent analysis results.
        
        Args:
            run_id: Run UUID
            feedback_output: Output from feedback agent
            correction_output: Output from correction agent
            
        Returns:
            True if updated successfully
        """
        pool = await self._get_pool()
        if not pool:
            return False
        
        try:
            async with pool.acquire() as conn:
                if feedback_output and correction_output:
                    failure_patterns_json = json.dumps([
                        p.model_dump(mode="json") for p in feedback_output.failure_patterns
                    ])
                    changes_json = json.dumps([
                        c.model_dump(mode="json") for c in correction_output.changes
                    ])
                    await conn.execute(
                        """
                        UPDATE prompt_optimization_runs 
                        SET failure_patterns = $1::jsonb, changes_proposed = $2::jsonb, changes_summary = $3
                        WHERE id = $4
                        """,
                        failure_patterns_json, changes_json, correction_output.summary, run_id
                    )
                elif feedback_output:
                    failure_patterns_json = json.dumps([
                        p.model_dump(mode="json") for p in feedback_output.failure_patterns
                    ])
                    await conn.execute(
                        "UPDATE prompt_optimization_runs SET failure_patterns = $1::jsonb WHERE id = $2",
                        failure_patterns_json, run_id
                    )
                elif correction_output:
                    changes_json = json.dumps([
                        c.model_dump(mode="json") for c in correction_output.changes
                    ])
                    await conn.execute(
                        """
                        UPDATE prompt_optimization_runs 
                        SET changes_proposed = $1::jsonb, changes_summary = $2
                        WHERE id = $3
                        """,
                        changes_json, correction_output.summary, run_id
                    )
            
            return True
            
        except Exception as e:
            logger.error(f"Failed to update run analysis: {e}")
            return False
    
    async def update_run_prompt(
        self,
        run_id: str,
        original_version: Optional[str],
        new_version: str,
        prompt_diff: str,
    ) -> bool:
        """
        Update run with new prompt version info.
        
        Args:
            run_id: Run UUID
            original_version: Original prompt version
            new_version: New prompt version
            prompt_diff: Diff summary
            
        Returns:
            True if updated successfully
        """
        pool = await self._get_pool()
        if not pool:
            return False
        
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE prompt_optimization_runs 
                    SET original_prompt_version = $1, new_prompt_version = $2, 
                        prompt_diff = $3, status = $4, run_completed_at = $5
                    WHERE id = $6
                    """,
                    original_version, new_version, prompt_diff,
                    OptimizationRunStatus.REVIEW.value, datetime.now(timezone.utc), run_id
                )
            
            return True
            
        except Exception as e:
            logger.error(f"Failed to update run prompt: {e}")
            return False

    async def update_run_preview(
        self,
        run_id: str,
        prompt_diff: str,
    ) -> bool:
        """
        Update a run with diff preview information before prompt upload.

        Args:
            run_id: Run UUID
            prompt_diff: Diff summary for the rewritten prompt preview

        Returns:
            True if updated successfully
        """
        pool = await self._get_pool()
        if not pool:
            return False

        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE prompt_optimization_runs
                    SET prompt_diff = $1, status = $2
                    WHERE id = $3
                    """,
                    prompt_diff,
                    OptimizationRunStatus.REVIEW.value,
                    run_id,
                )

            return True

        except Exception as e:
            logger.error(f"Failed to update run preview: {e}")
            return False
    
    async def get_run(self, run_id: str) -> Optional[dict]:
        """
        Get an optimization run by ID.
        
        Args:
            run_id: Run UUID
            
        Returns:
            Run data dict or None
        """
        pool = await self._get_pool()
        if not pool:
            return None
        
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT * FROM prompt_optimization_runs WHERE id = $1",
                    run_id
                )
                if row:
                    return dict(row)
            
            return None
            
        except Exception as e:
            logger.error(f"Failed to get run: {e}")
            return None
    
    async def get_runs_for_org(
        self,
        organization_id: str,
        limit: int = 10,
        status_filter: Optional[OptimizationRunStatus] = None,
    ) -> list[dict]:
        """
        Get optimization runs for an organization.
        
        Args:
            organization_id: Organization UUID
            limit: Maximum runs to return
            status_filter: Optional status filter
            
        Returns:
            List of run data dicts
        """
        pool = await self._get_pool()
        if not pool:
            return []
        
        try:
            async with pool.acquire() as conn:
                if status_filter:
                    rows = await conn.fetch(
                        """
                        SELECT id, prompt_name, status, trace_count, low_score_count,
                               run_started_at, run_completed_at, changes_summary, new_prompt_version
                        FROM prompt_optimization_runs 
                        WHERE organization_id = $1 AND status = $2
                        ORDER BY created_at DESC LIMIT $3
                        """,
                        organization_id, status_filter.value, limit
                    )
                else:
                    rows = await conn.fetch(
                        """
                        SELECT id, prompt_name, status, trace_count, low_score_count,
                               run_started_at, run_completed_at, changes_summary, new_prompt_version
                        FROM prompt_optimization_runs 
                        WHERE organization_id = $1
                        ORDER BY created_at DESC LIMIT $2
                        """,
                        organization_id, limit
                    )
                
                return [dict(row) for row in rows]
            
        except Exception as e:
            logger.error(f"Failed to get runs for org: {e}")
            return []
