"""
Session dependency for authentication routes.
"""

import logging
from typing import AsyncGenerator
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import Depends
from db.database_service import database_service

logger = logging.getLogger(__name__)


def _is_dead_connection(exc: Exception) -> bool:
    """Return True if exc is a closed/lost connection error from asyncpg via SQLAlchemy.

    FastAPI background tasks run within the request's AsyncExitStack, so the
    session from Depends(get_session) is kept alive for the entire background
    task duration.  If the task takes minutes, PostgreSQL may close the idle
    connection before the cleanup commit runs.

    Also covers the asyncpg internal protocol race (MagicStack/asyncpg#240)
    where Supavisor drops the server connection mid-read, causing::

        AttributeError: 'NoneType' object has no attribute 'cancelled'
    """
    from db.utils import is_transient_connection_error

    if is_transient_connection_error(exc):
        return True
    # SQLAlchemy wraps the original DBAPI exception in exc.orig
    orig = getattr(exc, "orig", None)
    if orig and "ConnectionDoesNotExistError" in type(orig).__name__:
        return True
    msg = str(exc).lower()
    return "connection was closed" in msg or "connectiondoesnotexist" in msg


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Get a PostgreSQL database session for FastAPI dependency injection."""
    # Ensure the database service is connected
    await database_service._ensure_connected()
    
    # Get the session from the connected database
    if database_service.database_type != "postgres":
        raise RuntimeError("PostgreSQL session requested but database type is not postgres")
    
    # Get the session factory from the connected postgres database
    try:
        session_factory = database_service.database.get_session_factory()
        session = session_factory()
    except Exception as e:
        raise RuntimeError(f"Failed to get PostgreSQL session: {str(e)}")
    
    handler_done = False
    try:
        yield session
        handler_done = True
        await session.commit()
    except Exception as exc:
        if handler_done and _is_dead_connection(exc):
            # The route handler completed successfully (and already committed its
            # own work).  The cleanup commit hit a stale connection — common when
            # a long-running BackgroundTask keeps the session alive past the DB
            # idle timeout.  Nothing left to commit or roll back; swallow it.
            logger.debug(
                "Session cleanup commit skipped — connection already closed "
                "(route handler completed successfully): %s", exc
            )
        else:
            try:
                await session.rollback()
            except Exception:
                pass  # connection may already be gone; ignore rollback failure
            raise
    finally:
        try:
            await session.close()
        except Exception:
            pass  # ignore close errors on already-dead connections