"""
Database abstraction layer for the Hobbes backend.
Supports PostgreSQL implementations.
"""

from .base import DatabaseInterface, RepositoryInterface
from .postgres.postgres_database import PostgresDatabase
from .repositories.base_repository import BaseRepository

__all__ = [
    'DatabaseInterface',
    'RepositoryInterface', 
    'PostgresDatabase',
    'BaseRepository'
] 