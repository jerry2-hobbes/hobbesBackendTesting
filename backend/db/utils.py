"""Shared database utilities."""

import logging

import asyncpg
from sqlalchemy.exc import DBAPIError

logger = logging.getLogger(__name__)


def _is_asyncpg_protocol_error(exc: Exception) -> bool:
    """Detect the asyncpg internal protocol race (MagicStack/asyncpg#240).

    When Supavisor (or any PgBouncer-style transaction pooler) silently
    closes the server connection while asyncpg is mid-read on the SSL
    socket, the protocol's ``waiter`` Future is already ``None`` by the
    time ``_dispatch_result`` tries to call ``.cancelled()`` on it.
    This surfaces as::

        AttributeError: 'NoneType' object has no attribute 'cancelled'

    The error is transient — the next connection from the pool will work.
    """
    if not isinstance(exc, AttributeError):
        return False
    msg = str(exc)
    return "'NoneType'" in msg and "'cancelled'" in msg


def is_transient_connection_error(exc: Exception) -> bool:
    """Return True for any transient asyncpg / connection error.

    Covers:
    * ``ConnectionDoesNotExistError`` (connection closed mid-operation)
    * asyncpg protocol race ``AttributeError`` (MagicStack/asyncpg#240)
    * ``InterfaceError`` with "connection is closed" messages
    """
    if is_connection_closed_error(exc):
        return True
    if _is_asyncpg_protocol_error(exc):
        return True
    # SQLAlchemy sometimes wraps the asyncpg error
    orig = getattr(exc, "orig", None)
    if orig is not None and _is_asyncpg_protocol_error(orig):
        return True
    msg = str(exc).lower()
    if "connection is closed" in msg or "ssl connection has been closed" in msg:
        return True
    return False


def is_connection_closed_error(exc: Exception) -> bool:
    """Check if an exception is a closed-connection error from asyncpg."""
    if isinstance(exc, asyncpg.exceptions.ConnectionDoesNotExistError):
        return True
    if isinstance(exc, DBAPIError) and isinstance(exc.orig, asyncpg.exceptions.ConnectionDoesNotExistError):
        return True
    return "ConnectionDoesNotExistError" in str(exc)
