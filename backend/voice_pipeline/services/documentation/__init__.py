"""Documentation-related services for the voice pipeline."""

from .crawler_service import get_documentation_crawler_service
from .service import get_documentation_service

__all__ = [
    "get_documentation_crawler_service",
    "get_documentation_service",
]
