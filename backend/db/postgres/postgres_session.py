"""
PostgreSQL session management utilities.
"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator, Optional
from uuid import uuid4
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy import text
from sqlalchemy.pool import NullPool
from ..database_service import database_service


def _is_lambda_runtime() -> bool:
    """True when running inside AWS Lambda (any function)."""
    return bool(os.getenv("AWS_LAMBDA_FUNCTION_NAME"))

logger = logging.getLogger(__name__)

_tables_checked = False

# Read replica engine/session factory (lazily initialized)
_read_replica_engine = None
_read_replica_session_factory = None
_read_replica_initialized = False


async def _ensure_read_replica() -> Optional[async_sessionmaker]:
    """Lazily initialize the read replica connection pool.

    Returns the read replica session factory if SUPABASE_DB_READ_HOST is set,
    otherwise returns None (callers fall back to the primary).
    """
    global _read_replica_engine, _read_replica_session_factory, _read_replica_initialized

    if _read_replica_initialized:
        return _read_replica_session_factory

    read_host = os.getenv("SUPABASE_DB_READ_HOST")
    if not read_host:
        _read_replica_initialized = True
        return None

    # Use read-specific user if set, otherwise fall back to primary user
    db_user = os.getenv("SUPABASE_DB_READ_USER") or os.getenv("SUPABASE_DB_USER")
    db_port = os.getenv("SUPABASE_DB_PORT", "6543")
    db_name = os.getenv("SUPABASE_DB_NAME", "postgres")
    db_password = os.getenv("SUPABASE_DB_PASSWORD")

    if not all([db_user, db_password]):
        logger.warning("Read replica host set but missing credentials, falling back to primary")
        _read_replica_initialized = True
        return None

    conn_string = f"postgresql+asyncpg://{db_user}:{db_password}@{read_host}:{db_port}/{db_name}"

    try:
        # See matching comment in PostgresDatabase.connect — use NullPool in
        # Lambda so fan-out invocations don't exhaust the Supabase pooler.
        engine_kwargs = dict(
            echo=False,
            connect_args={
                "statement_cache_size": 0,
                "prepared_statement_cache_size": 0,
                "prepared_statement_name_func": lambda: f"__asyncpg_{uuid4()}__",
            },
        )
        if _is_lambda_runtime():
            engine_kwargs["poolclass"] = NullPool
        else:
            # See matching note in postgres_database.py — stay small per
            # container to avoid starving the Supavisor transaction pool.
            engine_kwargs["pool_pre_ping"] = True
            engine_kwargs["pool_recycle"] = 300
            engine_kwargs["pool_size"] = 3
            engine_kwargs["max_overflow"] = 5
            engine_kwargs["pool_timeout"] = 30

        _read_replica_engine = create_async_engine(
            conn_string,
            **engine_kwargs,
        )
        _read_replica_session_factory = async_sessionmaker(
            _read_replica_engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

        # Test connection
        async with _read_replica_engine.begin() as conn:
            await conn.execute(text("SELECT 1"))

        logger.info("Read replica connection pool initialized: %s", read_host)
    except Exception as e:
        logger.warning("Failed to connect to read replica (%s): %s — falling back to primary", read_host, e)
        _read_replica_engine = None
        _read_replica_session_factory = None

    _read_replica_initialized = True
    return _read_replica_session_factory


@asynccontextmanager
async def get_postgres_session() -> AsyncGenerator[AsyncSession, None]:
    """Async context manager for getting an AsyncSession (for `async with`)."""
    # Ensure the database service is connected
    await database_service._ensure_connected()

    # Idempotently ensure tables exist (first use per process)
    global _tables_checked
    if not _tables_checked:
        try:
            # Best-effort: create missing tables
            await database_service.database._ensure_tables_exist()  # type: ignore[attr-defined]
        except Exception:
            # Do not block session creation if ensure fails
            pass
        _tables_checked = True

    # Validate database type
    if database_service.database_type != "postgres":
        raise RuntimeError("PostgreSQL session requested but database type is not postgres")

    # Create a new session from the factory
    try:
        session_factory = database_service.database.get_session_factory()
        session = session_factory()
    except Exception as e:
        raise RuntimeError(f"Failed to get PostgreSQL session: {str(e)}")

    try:
        yield session
    finally:
        await session.close()


@asynccontextmanager
async def get_postgres_read_session() -> AsyncGenerator[AsyncSession, None]:
    """Async context manager for read-only queries.

    Uses the local read replica if SUPABASE_DB_READ_HOST is configured
    (e.g. Asia region), otherwise transparently falls back to the primary.
    """
    replica_factory = await _ensure_read_replica()

    if replica_factory:
        session = replica_factory()
        try:
            yield session
        finally:
            await session.close()
    else:
        # Fall back to primary — same as get_postgres_session()
        async with get_postgres_session() as session:
            yield session

async def get_postgres_session_dep() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency that yields an AsyncSession (for `Depends`).

    FastAPI requires a plain async generator dependency so it can inject the
    yielded value (the AsyncSession). Use `get_postgres_session` for manual
    `async with` usage elsewhere in the codebase.
    """
    async with get_postgres_session() as session:
        yield session

async def init_postgres_db():
    """Initialize the PostgreSQL database connection."""
    # This function is now handled by the database service
    await database_service._ensure_connected()
    return database_service.database

async def close_postgres_db():
    """Close the PostgreSQL database connection."""
    # This function is now handled by the database service
    await database_service.disconnect()
