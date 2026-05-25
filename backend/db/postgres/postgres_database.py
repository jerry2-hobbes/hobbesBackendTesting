"""
PostgreSQL database implementation using SQLAlchemy and Supabase.
"""

import logging
import os
from typing import Optional
from uuid import uuid4
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import sessionmaker
from sqlalchemy import text
from sqlalchemy.pool import NullPool
from ..base import DatabaseInterface
from ..models import Base

logger = logging.getLogger(__name__)


def _is_lambda_runtime() -> bool:
    """True when running inside AWS Lambda (any function)."""
    return bool(os.getenv("AWS_LAMBDA_FUNCTION_NAME"))

class PostgresDatabase(DatabaseInterface):
    """PostgreSQL database implementation."""
    
    def __init__(self):
        self.engine = None
        self.session_factory = None
        self._connection_string = self._get_connection_string()
    
    def _get_connection_string(self) -> str:
        """Get database connection string from environment variables."""
        try:
            # Supabase connection details
            db_host = os.getenv("SUPABASE_DB_HOST")
            db_port = os.getenv("SUPABASE_DB_PORT", "5432")
            db_name = os.getenv("SUPABASE_DB_NAME")
            db_user = os.getenv("SUPABASE_DB_USER")
            db_password = os.getenv("SUPABASE_DB_PASSWORD")
            
            if not all([db_host, db_name, db_user, db_password]):
                raise ValueError("Missing required Supabase database environment variables")
            
            # Ensure port is valid
            try:
                port_int = int(db_port)
                if port_int <= 0 or port_int > 65535:
                    raise ValueError(f"Invalid port number: {db_port}")
            except ValueError as e:
                raise ValueError(f"Invalid port number '{db_port}': {e}")
            
            return f"postgresql+asyncpg://{db_user}:{db_password}@{db_host}:{db_port}/{db_name}"
            
        except Exception as e:
            raise ValueError(f"Failed to construct connection string: {e}")
    
    async def connect(self) -> None:
        """Establish database connection."""
        try:
            # In Lambda, each invocation handles a single request and is likely
            # frozen/destroyed immediately after. A per-invocation connection
            # pool with pool_size=20/max_overflow=30 can open up to 50 upstream
            # connections per warm container, which quickly exhausts the
            # Supabase pooler when Step Functions fans out (Parallel + Map
            # states). Use NullPool so each invocation opens exactly one
            # connection and releases it on finish.
            engine_kwargs = dict(
                echo=False,
                connect_args={
                    "statement_cache_size": 0,
                    "prepared_statement_cache_size": 0,
                    "prepared_statement_name_func": lambda: f"__asyncpg_{uuid4()}__",
                },
            )
            if _is_lambda_runtime():
                engine_kwargs["poolclass"] = NullPool
            else:
                # Supavisor transaction pooler has a finite server pool
                # (default_pool_size). Per-container engines must stay well
                # below it so concurrent Lambda fan-out from Step Functions
                # doesn't starve the pooler. pool_recycle forces connections
                # to rotate before Supavisor's client_idle_timeout so we
                # don't pull dead sockets out of the pool on checkout.
                engine_kwargs["pool_pre_ping"] = True
                engine_kwargs["pool_recycle"] = 300
                engine_kwargs["pool_size"] = 5
                engine_kwargs["max_overflow"] = 10
                engine_kwargs["pool_timeout"] = 30

            self.engine = create_async_engine(
                self._connection_string,
                **engine_kwargs,
            )
            
            self.session_factory = async_sessionmaker(
                self.engine,
                class_=AsyncSession,
                expire_on_commit=False
            )
            
            # Test connection
            async with self.engine.begin() as conn:
                await conn.execute(text("SELECT 1"))
            
            # Ensure required tables exist (idempotent)
            await self._ensure_tables_exist()
            
        except Exception as e:
            raise ConnectionError(f"Failed to connect to PostgreSQL: {str(e)}")
    
    async def _ensure_tables_exist(self):
        """Ensure all required tables exist."""
        try:
            logger.info("Ensuring database tables exist...")
            
            # Import all models to ensure they're registered with Base.metadata
            from ..models import (
                Organization, CompanyProfile, CompanyKeyFeature, HyperspellCredential,
                OrganizationScrapingMetadata, OrganizationScrapedUrl, User, OrganizationMember,
                OrganizationInvitation, Walkthrough, SessionRecording, SalesAgent,
                SessionTranscriptEntry, SessionInsights, SessionTokenUsage, SessionDiagnostics,
                KnowledgeSource, ProcessedPage, ProcessingError, SalesDemoSessionModel,
                CustomerDemoRecipeRecord, CustomerDemoRecipeVersion,
                DaytonaSandboxRun,
            )
            
            # Create all tables
            async with self.engine.begin() as conn:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))
                await conn.execute(text("""
                    DO $$
                    BEGIN
                        IF NOT EXISTS (
                            SELECT 1 FROM pg_type
                            WHERE typname = 'knowledge_gap_resolution_type'
                        ) THEN
                            CREATE TYPE knowledge_gap_resolution_type AS ENUM (
                                'prompt_update',
                                'other'
                            );
                        END IF;
                    END $$;
                """))
                await conn.run_sync(Base.metadata.create_all)
            
            logger.info("Database tables created/verified successfully")
            
        except Exception as e:
            logger.warning("Failed to create tables: %s", e)
            logger.warning("Tables may already exist or there may be a schema mismatch")
    
    async def disconnect(self) -> None:
        """Close database connection."""
        if self.engine:
            await self.engine.dispose()
            self.engine = None
            self.session_factory = None
    
    async def health_check(self) -> bool:
        """Check database health/connectivity."""
        try:
            if not self.engine:
                return False
            
            async with self.engine.begin() as conn:
                result = await conn.execute(text("SELECT 1"))
                return result.scalar() == 1
        except Exception:
            return False
    
    def get_session(self) -> AsyncSession:
        """Get a new database session."""
        if not self.session_factory:
            raise RuntimeError("Database not connected. Call connect() first.")
        return self.session_factory()
    
    def get_session_factory(self):
        """Get the session factory safely."""
        if not self.session_factory:
            raise RuntimeError("Database not connected. Call connect() first.")
        return self.session_factory
    
    def is_connected(self) -> bool:
        """Check if database is connected."""
        return self.engine is not None and self.session_factory is not None
