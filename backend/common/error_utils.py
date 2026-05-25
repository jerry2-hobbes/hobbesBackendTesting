"""Helpers for consistent exception logging."""

from __future__ import annotations


def describe_exception(exc: BaseException) -> str:
    """Return a stable exception description even when str(exc) is empty."""
    detail = str(exc).strip()
    if detail:
        return f"{exc.__class__.__name__}: {detail}"
    return f"{exc.__class__.__name__}: {exc!r}"

