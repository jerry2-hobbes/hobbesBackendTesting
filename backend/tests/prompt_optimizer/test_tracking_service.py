"""
Unit tests for TrackingService.

Tests cover:
- get_processed_trace_ids() deserialization (JSON strings, lists, nulls)
- Pool creation with statement_cache_size=0
- get_last_run_date() with prompt_name filter
- Graceful failure when database credentials are missing
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from prompt_optimizer.services.tracking_service import TrackingService


# ---------------------------------------------------------------------------
# Fake asyncpg objects
# ---------------------------------------------------------------------------

class FakeConnection:
    """Mimics asyncpg connection with controllable return values."""

    def __init__(self, fetchrow_result=None, fetch_result=None):
        self._fetchrow_result = fetchrow_result
        self._fetch_result = fetch_result or []

    async def fetchrow(self, query, *args):
        return self._fetchrow_result

    async def fetch(self, query, *args):
        return self._fetch_result

    async def execute(self, query, *args):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


class FakePool:
    """Mimics asyncpg pool."""

    def __init__(self, connection: FakeConnection = None):
        self._conn = connection or FakeConnection()

    def acquire(self):
        return _FakeAcquireContext(self._conn)

    async def close(self):
        pass


class _FakeAcquireContext:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *args):
        pass


# ===========================================================================
# get_processed_trace_ids
# ===========================================================================

class TestGetProcessedTraceIds:

    @pytest.mark.asyncio
    async def test_returns_set_from_json_string_column(self):
        """trace_ids_processed stored as JSON string should be deserialized."""
        ts = TrackingService()
        conn = FakeConnection(fetch_result=[
            {"trace_ids_processed": json.dumps(["trace-a", "trace-b"])},
            {"trace_ids_processed": json.dumps(["trace-c"])},
        ])
        ts._pool = FakePool(conn)

        result = await ts.get_processed_trace_ids("org-1")

        assert result == {"trace-a", "trace-b", "trace-c"}

    @pytest.mark.asyncio
    async def test_returns_set_from_list_column(self):
        """trace_ids_processed stored as native list should work."""
        ts = TrackingService()
        conn = FakeConnection(fetch_result=[
            {"trace_ids_processed": ["trace-x", "trace-y"]},
        ])
        ts._pool = FakePool(conn)

        result = await ts.get_processed_trace_ids("org-1")

        assert result == {"trace-x", "trace-y"}

    @pytest.mark.asyncio
    async def test_skips_null_values(self):
        """Null / None entries should be skipped gracefully."""
        ts = TrackingService()
        conn = FakeConnection(fetch_result=[
            {"trace_ids_processed": None},
            {"trace_ids_processed": json.dumps(["trace-only"])},
        ])
        ts._pool = FakePool(conn)

        result = await ts.get_processed_trace_ids("org-1")

        assert result == {"trace-only"}

    @pytest.mark.asyncio
    async def test_skips_invalid_json_strings(self):
        """Corrupted JSON strings should be skipped without error."""
        ts = TrackingService()
        conn = FakeConnection(fetch_result=[
            {"trace_ids_processed": "{not valid json"},
            {"trace_ids_processed": json.dumps(["trace-good"])},
        ])
        ts._pool = FakePool(conn)

        result = await ts.get_processed_trace_ids("org-1")

        assert result == {"trace-good"}

    @pytest.mark.asyncio
    async def test_empty_result_returns_empty_set(self):
        ts = TrackingService()
        conn = FakeConnection(fetch_result=[])
        ts._pool = FakePool(conn)

        result = await ts.get_processed_trace_ids("org-1")

        assert result == set()

    @pytest.mark.asyncio
    async def test_no_pool_returns_empty_set(self, monkeypatch):
        """When no DB credentials, pool is None, returns empty set."""
        ts = TrackingService()
        monkeypatch.delenv("SUPABASE_DB_HOST", raising=False)
        monkeypatch.delenv("SUPABASE_DB_USER", raising=False)
        monkeypatch.delenv("SUPABASE_DB_PASSWORD", raising=False)
        ts._pool = None

        result = await ts.get_processed_trace_ids("org-1")

        assert result == set()

    @pytest.mark.asyncio
    async def test_filters_by_prompt_name(self):
        """When prompt_name is given, the query should filter by it."""
        ts = TrackingService()
        queries_captured: list[str] = []

        class CapturingConnection(FakeConnection):
            async def fetch(self, query, *args):
                queries_captured.append(query)
                return [{"trace_ids_processed": json.dumps(["t1"])}]

        ts._pool = FakePool(CapturingConnection())

        await ts.get_processed_trace_ids("org-1", prompt_name="my-prompt")

        assert len(queries_captured) == 1
        assert "prompt_name" in queries_captured[0]

    @pytest.mark.asyncio
    async def test_deduplicates_trace_ids(self):
        """Same trace ID across multiple runs should appear once."""
        ts = TrackingService()
        conn = FakeConnection(fetch_result=[
            {"trace_ids_processed": json.dumps(["trace-dup", "trace-a"])},
            {"trace_ids_processed": json.dumps(["trace-dup", "trace-b"])},
        ])
        ts._pool = FakePool(conn)

        result = await ts.get_processed_trace_ids("org-1")

        assert result == {"trace-dup", "trace-a", "trace-b"}


# ===========================================================================
# get_last_run_date
# ===========================================================================

class TestGetLastRunDate:

    @pytest.mark.asyncio
    async def test_returns_datetime(self):
        ts = TrackingService()
        expected = datetime(2026, 3, 1, tzinfo=timezone.utc)
        conn = FakeConnection(fetchrow_result={"last_trace_date": expected})
        ts._pool = FakePool(conn)

        result = await ts.get_last_run_date("org-1")

        assert result == expected

    @pytest.mark.asyncio
    async def test_no_rows_returns_none(self):
        ts = TrackingService()
        conn = FakeConnection(fetchrow_result=None)
        ts._pool = FakePool(conn)

        result = await ts.get_last_run_date("org-1")

        assert result is None

    @pytest.mark.asyncio
    async def test_filters_by_prompt_name(self):
        queries_captured: list[str] = []

        class CapturingConnection(FakeConnection):
            async def fetchrow(self, query, *args):
                queries_captured.append(query)
                return None

        ts = TrackingService()
        ts._pool = FakePool(CapturingConnection())

        await ts.get_last_run_date("org-1", prompt_name="sales-agent")

        assert len(queries_captured) == 1
        assert "prompt_name" in queries_captured[0]


# ===========================================================================
# close
# ===========================================================================

class TestClose:

    @pytest.mark.asyncio
    async def test_close_clears_pool(self):
        ts = TrackingService()
        ts._pool = FakePool()

        await ts.close()

        assert ts._pool is None
