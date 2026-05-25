"""
A/B Test Tracking Service.

Manages A/B test run records in PostgreSQL using asyncpg.
Follows the same direct-connection pattern as TrackingService.
"""

import json
import logging
import os
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

import asyncpg

logger = logging.getLogger(__name__)


class ABTestTrackingService:
    """
    Manages A/B test run tracking in PostgreSQL.

    Uses asyncpg direct connection (same pattern as TrackingService)
    to avoid Supabase load balancer issues.
    """

    def __init__(self):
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
                logger.warning("Database credentials not configured for ABTestTrackingService")
                return None

            self._pool = await asyncpg.create_pool(
                host=host,
                user=user,
                password=password,
                port=port,
                database=database,
                min_size=1,
                max_size=5,
                statement_cache_size=0,
            )
            logger.info("ABTestTrackingService: database pool created")
            return self._pool

        except Exception as e:
            logger.error(f"ABTestTrackingService: failed to create pool: {e}")
            return None

    async def close(self):
        """Close the connection pool."""
        if self._pool:
            await self._pool.close()
            self._pool = None

    # -------------------------------------------------------------------------
    # CREATE
    # -------------------------------------------------------------------------

    async def create_ab_test_run(
        self,
        optimization_run_id: str,
        organization_id: str,
        prompt_name: str,
        production_version: Optional[str] = None,
        staging_version: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Optional[str]:
        """
        Create a new A/B test run record.

        Returns:
            Run ID (UUID string) or None on failure.
        """
        pool = await self._get_pool()
        if not pool:
            return None

        try:
            run_id = str(uuid4())
            now = datetime.now(timezone.utc)

            async with pool.acquire() as conn:
                if user_id:
                    await conn.execute(
                        """
                        INSERT INTO prompt_ab_test_runs
                            (id, optimization_run_id, organization_id, prompt_name,
                             production_prompt_version, staging_prompt_version,
                             status, started_at, created_by_user_id)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                        """,
                        run_id,
                        optimization_run_id,
                        organization_id,
                        prompt_name,
                        production_version,
                        staging_version,
                        "running",
                        now,
                        user_id,
                    )
                else:
                    await conn.execute(
                        """
                        INSERT INTO prompt_ab_test_runs
                            (id, optimization_run_id, organization_id, prompt_name,
                             production_prompt_version, staging_prompt_version,
                             status, started_at)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                        """,
                        run_id,
                        optimization_run_id,
                        organization_id,
                        prompt_name,
                        production_version,
                        staging_version,
                        "running",
                        now,
                    )

            logger.info(f"Created A/B test run {run_id} for opt run {optimization_run_id}")
            return run_id

        except Exception as e:
            logger.error(f"Failed to create A/B test run: {e}")
            return None

    # -------------------------------------------------------------------------
    # UPDATE helpers
    # -------------------------------------------------------------------------

    async def update_status(
        self,
        run_id: str,
        status: str,
        error_message: Optional[str] = None,
    ) -> bool:
        """Update the status (and optionally error) of an A/B test run."""
        pool = await self._get_pool()
        if not pool:
            return False

        try:
            now = datetime.now(timezone.utc)
            async with pool.acquire() as conn:
                if status in ("completed", "failed"):
                    await conn.execute(
                        """
                        UPDATE prompt_ab_test_runs
                        SET status = $1, error_message = $2, completed_at = $3
                        WHERE id = $4
                        """,
                        status, error_message, now, run_id,
                    )
                else:
                    await conn.execute(
                        "UPDATE prompt_ab_test_runs SET status = $1 WHERE id = $2",
                        status, run_id,
                    )
            return True
        except Exception as e:
            logger.error(f"Failed to update A/B test status: {e}")
            return False

    async def update_datasets(
        self,
        run_id: str,
        datasets_used: list[dict],
    ) -> bool:
        """Update the datasets_used JSONB column."""
        pool = await self._get_pool()
        if not pool:
            return False

        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE prompt_ab_test_runs SET datasets_used = $1::jsonb WHERE id = $2",
                    json.dumps(datasets_used), run_id,
                )
            return True
        except Exception as e:
            logger.error(f"Failed to update A/B test datasets: {e}")
            return False

    async def update_experiment_runs(
        self,
        run_id: str,
        production_run_ids: list[dict],
        staging_run_ids: list[dict],
    ) -> bool:
        """Update the experiment run reference columns."""
        pool = await self._get_pool()
        if not pool:
            return False

        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE prompt_ab_test_runs
                    SET production_run_ids = $1::jsonb, staging_run_ids = $2::jsonb
                    WHERE id = $3
                    """,
                    json.dumps(production_run_ids),
                    json.dumps(staging_run_ids),
                    run_id,
                )
            return True
        except Exception as e:
            logger.error(f"Failed to update A/B test experiment runs: {e}")
            return False

    async def update_scores_and_result(
        self,
        run_id: str,
        production_scores: dict,
        staging_scores: dict,
        production_overall_avg: Optional[float],
        staging_overall_avg: Optional[float],
        result: str,
    ) -> bool:
        """Update scores, overall averages, and result."""
        pool = await self._get_pool()
        if not pool:
            return False

        try:
            now = datetime.now(timezone.utc)
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE prompt_ab_test_runs
                    SET production_scores = $1::jsonb,
                        staging_scores = $2::jsonb,
                        production_overall_avg = $3,
                        staging_overall_avg = $4,
                        result = $5,
                        status = 'completed',
                        completed_at = $6
                    WHERE id = $7
                    """,
                    json.dumps(production_scores),
                    json.dumps(staging_scores),
                    production_overall_avg,
                    staging_overall_avg,
                    result,
                    now,
                    run_id,
                )
            return True
        except Exception as e:
            logger.error(f"Failed to update A/B test scores: {e}")
            return False

    # -------------------------------------------------------------------------
    # READ
    # -------------------------------------------------------------------------

    async def get_ab_test_run(self, run_id: str) -> Optional[dict]:
        """Get a single A/B test run by ID."""
        pool = await self._get_pool()
        if not pool:
            return None

        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT * FROM prompt_ab_test_runs WHERE id = $1", run_id,
                )
            if row:
                return self._parse_jsonb_fields(dict(row))
            return None
        except Exception as e:
            logger.error(f"Failed to get A/B test run: {e}")
            return None

    async def get_ab_test_for_optimization_run(
        self, optimization_run_id: str,
    ) -> Optional[dict]:
        """Get the A/B test run linked to an optimization run."""
        pool = await self._get_pool()
        if not pool:
            return None

        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT * FROM prompt_ab_test_runs
                    WHERE optimization_run_id = $1
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    optimization_run_id,
                )
            if row:
                return self._parse_jsonb_fields(dict(row))
            return None
        except Exception as e:
            logger.error(f"Failed to get A/B test for optimization run: {e}")
            return None

    async def get_ab_tests_for_org(
        self, organization_id: str, limit: int = 10,
    ) -> list[dict]:
        """List A/B test runs for an organization."""
        pool = await self._get_pool()
        if not pool:
            return []

        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT * FROM prompt_ab_test_runs
                    WHERE organization_id = $1
                    ORDER BY created_at DESC
                    LIMIT $2
                    """,
                    organization_id, limit,
                )
            return [self._parse_jsonb_fields(dict(r)) for r in rows]
        except Exception as e:
            logger.error(f"Failed to list A/B test runs: {e}")
            return []

    # -------------------------------------------------------------------------
    # JSONB parsing helper
    # -------------------------------------------------------------------------

    @staticmethod
    def _parse_jsonb_fields(row: dict) -> dict:
        """Parse JSONB columns that asyncpg may return as strings."""
        jsonb_fields = [
            "datasets_used",
            "production_run_ids",
            "staging_run_ids",
            "production_scores",
            "staging_scores",
        ]
        for field in jsonb_fields:
            val = row.get(field)
            if isinstance(val, str):
                try:
                    row[field] = json.loads(val)
                except (json.JSONDecodeError, TypeError):
                    pass
        return row
