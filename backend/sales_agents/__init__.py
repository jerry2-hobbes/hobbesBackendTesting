"""
Sales Agent module for user-editable AI agent configuration.
"""

from .router import router
from .schemas import (
    SalesAgentCreate,
    SalesAgentUpdate,
    SalesAgentResponse,
    SalesAgentDeleteResponse
)
from .service import SalesAgentService

__all__ = [
    'router',
    'SalesAgentCreate',
    'SalesAgentUpdate',
    'SalesAgentResponse',
    'SalesAgentDeleteResponse',
    'SalesAgentService'
]
