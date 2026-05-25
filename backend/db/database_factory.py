"""
Database factory for switching between PostgreSQL amd amu ptjer implementations (currently not supported).
"""

import os
from typing import Optional
from .base import DatabaseInterface
from .postgres.postgres_database import PostgresDatabase

class DatabaseFactory:
    """Factory for creating database instances."""
    
    @staticmethod
    def create_database(database_type: Optional[str] = None) -> DatabaseInterface:
        """
        Create a database instance based on configuration.
        
        Args:
            database_type: The type of database to create ('postgres', or None for auto-detect)
        
        Returns:
            DatabaseInterface: The configured database instance
        """
        if database_type is None:
            database_type = os.getenv("DATABASE_TYPE", "postgres").lower()
        
        if database_type == "postgres":
            return PostgresDatabase()
        else:
            raise ValueError(f"Unsupported database type: {database_type}. Only 'postgres' is supported.")
    
    @staticmethod
    def get_current_database_type() -> str:
        """Get the current database type from environment variables."""
        return os.getenv("DATABASE_TYPE", "postgres").lower()
    
    @staticmethod
    def is_postgres_enabled() -> bool:
        """Check if PostgreSQL is enabled."""
        return DatabaseFactory.get_current_database_type() == "postgres" 