"""
Storage module for handling file uploads/downloads with Supabase Storage.
"""

from typing import Any

__all__ = ["storage_service", "router"]


def __getattr__(name: str) -> Any:
    if name == "storage_service":
        from .service import storage_service

        return storage_service
    if name == "router":
        from .router import router

        return router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
