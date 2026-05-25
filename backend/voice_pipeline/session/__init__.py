"""Session helpers for the voice pipeline package."""

from .background_research import is_essentially_fake_email, run_background_research
from .connection_capacity import CONNECTIONS_KEY, check_and_increment_connections, decrement_connections

__all__ = [
    "CONNECTIONS_KEY",
    "check_and_increment_connections",
    "decrement_connections",
    "is_essentially_fake_email",
    "run_background_research",
]
