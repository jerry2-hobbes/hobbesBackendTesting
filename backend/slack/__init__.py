"""
Slack bot integration module for Hobbes.

Provides:
- OAuth flow for workspace installation
- Events API handling for @mentions
- Notification service for qualified leads
- Digest service for daily/weekly summaries
"""

from .api import router as slack_router

__all__ = ["slack_router"]
