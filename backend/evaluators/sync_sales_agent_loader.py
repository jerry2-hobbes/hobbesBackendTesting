"""
Synchronous sales agent loader for evaluator APIs.

This module provides synchronous database access using a separate engine
with NullPool to avoid event loop cleanup issues in request-driven eval flows.
"""

import logging
import os
from pathlib import Path
from typing import Any
from uuid import UUID
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy.pool import NullPool
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Load environment variables
env_path = Path(__file__).parent.parent / ".env"
if env_path.exists():
    load_dotenv(env_path)
    logger.info(f"Loaded .env from {env_path}")
else:
    logger.warning(f".env file not found at {env_path}")

# Cache for the sync engine
_sync_engine = None
_sync_session_factory = None


def _get_sync_engine():
    """Get or create a synchronous database engine with NullPool."""
    global _sync_engine, _sync_session_factory
    
    if _sync_engine is None:
        # Get connection details from environment (using Supabase variables)
        host = os.getenv("SUPABASE_DB_HOST")
        port = os.getenv("SUPABASE_DB_PORT", "5432")
        user = os.getenv("SUPABASE_DB_USER")
        password = os.getenv("SUPABASE_DB_PASSWORD")
        db_name = os.getenv("SUPABASE_DB_NAME")
        
        # Debug logging (without password)
        logger.info(f"Database connection config: host={host}, port={port}, user={user}, db={db_name}")
        
        # Validate required variables
        if not all([host, user, password, db_name]):
            missing = []
            if not host: missing.append("SUPABASE_DB_HOST")
            if not user: missing.append("SUPABASE_DB_USER")
            if not password: missing.append("SUPABASE_DB_PASSWORD")
            if not db_name: missing.append("SUPABASE_DB_NAME")
            
            raise ValueError(
                f"Missing required database environment variables: {', '.join(missing)}. "
                "Please ensure your .env file is loaded and contains these variables."
            )
        
        # Create synchronous connection string (using psycopg2)
        connection_string = f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{db_name}"
        
        # Create engine with NullPool to avoid connection pooling issues
        _sync_engine = create_engine(
            connection_string,
            echo=False,
            poolclass=NullPool,  # No connection pooling - create/dispose each time
        )
        
        _sync_session_factory = sessionmaker(
            _sync_engine,
            class_=Session,
            expire_on_commit=False
        )
        
        logger.info("Created synchronous database engine with NullPool")
    
    return _sync_engine, _sync_session_factory


def list_sales_agents() -> list[dict[str, Any]]:
    """
    List all active sales agents from the database using synchronous access.
    
    Returns:
        List of sales agent info dicts with keys:
        - id: UUID string
        - name: Agent name in DB
        - organization_id: Organization UUID string
        - agent_name: White-label agent name
        - company_name: White-label company name
        - description: Agent description
        - is_active: Whether agent is active
    """
    try:
        # Import models
        from db.models.sales_agent import SalesAgent
        import db.models  # Ensure all models are loaded
        
        # Get sync engine and session factory
        engine, session_factory = _get_sync_engine()
        
        # Create a new session
        session = session_factory()
        
        try:
            # Query all active sales agents
            result = session.execute(
                select(SalesAgent).where(SalesAgent.is_active == True)
            )
            agents = result.scalars().all()
            
            agent_list = []
            for agent in agents:
                agent_list.append({
                    "id": str(agent.id),
                    "name": agent.name,
                    "organization_id": str(agent.organization_id),
                    "agent_name": agent.agent_name or "Hobbes",
                    "company_name": agent.company_name or "Hobbes",
                    "description": agent.description,
                    "is_active": agent.is_active,
                })
            
            logger.info(f"Found {len(agent_list)} active sales agents (sync)")
            return agent_list
            
        finally:
            # Always close the session
            session.close()
            
    except Exception as e:
        logger.error(f"Failed to list sales agents (sync): {e}", exc_info=True)
        return []


def get_sales_agent_by_id(agent_id: str | UUID) -> dict[str, Any] | None:
    """
    Get a specific sales agent by ID using synchronous access.
    
    Args:
        agent_id: Agent UUID (string or UUID object)
        
    Returns:
        Agent info dict with same structure as list_sales_agents(), or None if not found
    """
    try:
        # Import models
        from db.models.sales_agent import SalesAgent
        import db.models
        
        # Convert to UUID if string
        if isinstance(agent_id, str):
            agent_id = UUID(agent_id)
        
        # Get sync engine and session factory
        engine, session_factory = _get_sync_engine()
        
        # Create a new session
        session = session_factory()
        
        try:
            # Query the specific agent
            result = session.execute(
                select(SalesAgent).where(
                    SalesAgent.id == agent_id,
                    SalesAgent.is_active == True
                )
            )
            agent = result.scalar_one_or_none()
            
            if agent is None:
                logger.warning(f"Sales agent {agent_id} not found or not active (sync)")
                return None
            
            return {
                "id": str(agent.id),
                "name": agent.name,
                "organization_id": str(agent.organization_id),
                "agent_name": agent.agent_name or "Hobbes",
                "company_name": agent.company_name or "Hobbes",
                "description": agent.description,
                "is_active": agent.is_active,
            }
            
        finally:
            session.close()
            
    except Exception as e:
        logger.error(f"Failed to get sales agent {agent_id} (sync): {e}", exc_info=True)
        return None


def get_sales_agent_by_org(organization_id: str | UUID) -> list[dict[str, Any]]:
    """
    Get all sales agents for an organization using synchronous access.
    
    Args:
        organization_id: Organization UUID (string or UUID object)
        
    Returns:
        List of agent info dicts for the organization
    """
    try:
        # Import models
        from db.models.sales_agent import SalesAgent
        import db.models
        
        # Convert to UUID if string
        if isinstance(organization_id, str):
            organization_id = UUID(organization_id)
        
        # Get sync engine and session factory
        engine, session_factory = _get_sync_engine()
        
        # Create a new session
        session = session_factory()
        
        try:
            # Query agents for this organization
            result = session.execute(
                select(SalesAgent).where(
                    SalesAgent.organization_id == organization_id,
                    SalesAgent.is_active == True
                )
            )
            agents = result.scalars().all()
            
            agent_list = []
            for agent in agents:
                agent_list.append({
                    "id": str(agent.id),
                    "name": agent.name,
                    "organization_id": str(agent.organization_id),
                    "agent_name": agent.agent_name or "Hobbes",
                    "company_name": agent.company_name or "Hobbes",
                    "description": agent.description,
                    "is_active": agent.is_active,
                })
            
            logger.info(f"Found {len(agent_list)} active sales agents for org {organization_id} (sync)")
            return agent_list
            
        finally:
            session.close()
            
    except Exception as e:
        logger.error(f"Failed to get sales agents for org {organization_id} (sync): {e}", exc_info=True)
        return []


def build_prompt_for_agent(agent_id: str | UUID, use_langfuse: bool = True) -> tuple[str, Any]:
    """
    Build the complete sales agent prompt for an agent.
    Uses the shared phone runtime builder with synchronous database access.
    
    Args:
        agent_id: UUID string of the sales agent
        use_langfuse: Whether to try Langfuse first
        
    Returns:
        Tuple of (prompt_text, langfuse_prompt_object)
    """
    from db.models.sales_agent import SalesAgent
    from voice_pipeline.services.sales_agent_service import build_prompt_from_langfuse_or_local

    if isinstance(agent_id, str):
        agent_id = UUID(agent_id)

    _, session_factory = _get_sync_engine()
    session = session_factory()
    try:
        result = session.execute(
            select(SalesAgent).where(
                SalesAgent.id == agent_id,
                SalesAgent.is_active == True
            )
        )
        agent_model = result.scalar_one_or_none()
        if not agent_model:
            logger.warning(f"Sales agent {agent_id} not found, using default prompt")
            return "You are Hobbes, a sales agent for Hobbes.", None

        org_name_result = session.execute(
            text("SELECT name FROM organizations WHERE id = :org_id"),
            {"org_id": str(agent_model.organization_id)},
        )
        organization_name = org_name_result.scalar_one_or_none()
    finally:
        session.close()

    prompt_text, prompt_obj = build_prompt_from_langfuse_or_local(
        sales_agent=agent_model,
        organization_name=organization_name,
        use_langfuse=use_langfuse,
        langfuse_label="production",
        prefer_org_prompt=True,
        allow_generic_langfuse_prompt=False,
    )
    return prompt_text, prompt_obj
