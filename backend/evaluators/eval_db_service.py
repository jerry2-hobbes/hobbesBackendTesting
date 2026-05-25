"""
Synchronous database service for evaluator APIs.

Provides sync database operations to persist eval runs and run items
to Supabase. LangFuse remains the source of truth for datasets and evaluators.

Tables used:
- eval_runs: Stores experiment run metadata
- eval_run_items: Stores per-item outputs, trace IDs, and scores
"""

import os
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID
import json

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

# Default IDs for local/dev evaluator operations
DEFAULT_ORG_ID = "aaca0efd-d49a-4179-887e-89d2d7853096"
DEFAULT_USER_ID = "233b2e13-c596-44e9-89c2-ad2e2989edf9"

_engine: Optional[Engine] = None


def _get_engine() -> Engine:
    """Get or create SQLAlchemy sync engine for Supabase."""
    global _engine
    if _engine is not None:
        return _engine
    
    # Try different env var names for database URL
    database_url = (
        os.getenv("DATABASE_URL") or 
        os.getenv("SUPABASE_DB_URL") or
        os.getenv("POSTGRES_URL")
    )
    
    # If no full URL provided, construct from individual components
    if not database_url:
        host = os.getenv("SUPABASE_DB_HOST")
        port = os.getenv("SUPABASE_DB_PORT", "5432")
        user = os.getenv("SUPABASE_DB_USER")
        password = os.getenv("SUPABASE_DB_PASSWORD")
        db_name = os.getenv("SUPABASE_DB_NAME", "postgres")
        
        if host and user and password:
            # Construct the database URL from components
            database_url = f"postgresql://{user}:{password}@{host}:{port}/{db_name}"
            logger.info(f"Constructed database URL from components: host={host}, port={port}, db={db_name}")
        else:
            missing = []
            if not host: missing.append("SUPABASE_DB_HOST")
            if not user: missing.append("SUPABASE_DB_USER")
            if not password: missing.append("SUPABASE_DB_PASSWORD")
            raise ValueError(
                f"Database connection not configured. Missing: {', '.join(missing)}. "
                "Either set DATABASE_URL/SUPABASE_DB_URL/POSTGRES_URL or individual components "
                "(SUPABASE_DB_HOST, SUPABASE_DB_USER, SUPABASE_DB_PASSWORD)"
            )
    
    # Convert asyncpg URL to psycopg2 if needed
    if "postgresql+asyncpg" in database_url:
        database_url = database_url.replace("postgresql+asyncpg", "postgresql")
    elif database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql://", 1)
    
    _engine = create_engine(database_url, pool_pre_ping=True)
    logger.info("Created sync database engine for evaluator service")
    return _engine


def _ensure_placeholder_dataset(
    dataset_name: str,
    organization_id: str = DEFAULT_ORG_ID,
    user_id: str = DEFAULT_USER_ID,
) -> str:
    """
    Ensure a placeholder dataset exists for LangFuse datasets.
    
    Args:
        dataset_name: Name of the LangFuse dataset
        organization_id: Organization ID
        user_id: User ID
        
    Returns:
        Dataset ID (UUID string)
    """
    engine = _get_engine()
    
    with engine.connect() as conn:
        # Try to find existing dataset by name and org
        result = conn.execute(
            text("""
                SELECT id FROM eval_datasets 
                WHERE name = :name AND organization_id = :org_id
                LIMIT 1
            """),
            {"name": dataset_name, "org_id": organization_id}
        )
        row = result.fetchone()
        
        if row:
            return str(row[0])
        
        # Create placeholder dataset if it doesn't exist
        result = conn.execute(
            text("""
                INSERT INTO eval_datasets (
                    organization_id,
                    name,
                    description,
                    prompt_name,
                    metadata,
                    created_by_user_id
                ) VALUES (
                    :org_id,
                    :name,
                    :description,
                    :prompt_name,
                    :metadata,
                    :user_id
                )
                RETURNING id
            """),
            {
                "org_id": organization_id,
                "name": dataset_name,
                "description": f"LangFuse dataset: {dataset_name}",
                "prompt_name": "langfuse-dataset",
                "metadata": json.dumps({"source": "langfuse", "langfuse_dataset_name": dataset_name}),
                "user_id": user_id,
            }
        )
        conn.commit()
        row = result.fetchone()
        dataset_id = str(row[0])
        logger.info(f"Created placeholder dataset for '{dataset_name}': {dataset_id}")
        return dataset_id


def create_eval_run(
    dataset_name: str,
    prompt_name: str = "experiment",
    prompt_version: str = "latest",
    metadata: Optional[Dict[str, Any]] = None,
    organization_id: str = DEFAULT_ORG_ID,
    user_id: str = DEFAULT_USER_ID,
    dataset_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Create a new eval run record in Supabase.
    
    Args:
        dataset_name: Name of the dataset being evaluated (from LangFuse)
        prompt_name: Name of the prompt used
        prompt_version: Version of the prompt
        metadata: Additional metadata (optional)
        organization_id: Organization ID (default provided)
        user_id: User ID (default provided)
        dataset_id: Optional dataset ID (will be auto-created if not provided)
        
    Returns:
        Dict with run details including 'id'
    """
    engine = _get_engine()
    
    # Ensure we have a dataset_id (create placeholder if needed)
    if not dataset_id:
        dataset_id = _ensure_placeholder_dataset(dataset_name, organization_id, user_id)
    
    # Metadata should include dataset info for reference
    full_metadata = {
        "dataset_name": dataset_name,
        "source": "evals_api",
        **(metadata or {})
    }
    
    with engine.connect() as conn:
        result = conn.execute(
            text("""
                INSERT INTO eval_runs (
                    organization_id,
                    dataset_id,
                    prompt_name,
                    prompt_version,
                    status,
                    metadata,
                    created_by_user_id,
                    started_at
                ) VALUES (
                    :org_id,
                    :dataset_id,
                    :prompt_name,
                    :prompt_version,
                    'running',
                    :metadata,
                    :user_id,
                    NOW()
                )
                RETURNING id, organization_id, dataset_id, prompt_name, prompt_version,
                          status, config, metadata, created_by_user_id, started_at, created_at
            """),
            {
                "org_id": organization_id,
                "dataset_id": dataset_id,
                "prompt_name": prompt_name,
                "prompt_version": prompt_version,
                "metadata": json.dumps(full_metadata),
                "user_id": user_id,
            }
        )
        conn.commit()
        row = result.fetchone()
        
        return {
            "id": str(row[0]),
            "organization_id": str(row[1]),
            "dataset_id": str(row[2]),
            "prompt_name": row[3],
            "prompt_version": row[4],
            "status": row[5],
            "config": row[6],
            "metadata": row[7],
            "created_by_user_id": str(row[8]) if row[8] else None,
            "started_at": row[9],
            "created_at": row[10],
        }


def _ensure_dataset_item(
    dataset_id: str,
    langfuse_item_id: str,
    input_vars: Dict[str, Any],
    user_id: str = DEFAULT_USER_ID,
) -> str:
    """
    Ensure a dataset item exists for a LangFuse dataset item.
    Uses the LangFuse item ID directly as the local ID.
    
    Args:
        dataset_id: Local dataset ID
        langfuse_item_id: LangFuse item ID (UUID)
        input_vars: Input variables (persona, goal, constraints)
        user_id: User ID
        
    Returns:
        Dataset item ID (same as langfuse_item_id)
    """
    engine = _get_engine()
    
    with engine.connect() as conn:
        # Try to find existing item by ID
        result = conn.execute(
            text("""
                SELECT id FROM eval_dataset_items
                WHERE id = :item_id
                LIMIT 1
            """),
            {"item_id": langfuse_item_id}
        )
        row = result.fetchone()
        
        if row:
            return str(row[0])
        
        # Create placeholder dataset item with LangFuse ID as the primary key
        result = conn.execute(
            text("""
                INSERT INTO eval_dataset_items (
                    id,
                    dataset_id,
                    input_vars,
                    langfuse_item_id,
                    created_by_user_id
                ) VALUES (
                    :item_id,
                    :dataset_id,
                    :input_vars,
                    :langfuse_id,
                    :user_id
                )
                RETURNING id
            """),
            {
                "item_id": langfuse_item_id,
                "dataset_id": dataset_id,
                "input_vars": json.dumps(input_vars),
                "langfuse_id": langfuse_item_id,
                "user_id": user_id,
            }
        )
        conn.commit()
        row = result.fetchone()
        item_id = str(row[0])
        logger.debug(f"Created placeholder dataset item with LangFuse ID: {item_id}")
        return item_id


def create_eval_run_item(
    run_id: str,
    dataset_id: str,
    langfuse_item_id: str,
    input_vars: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Create a new eval run item record (initially queued).
    
    Args:
        run_id: Parent run ID
        dataset_id: Parent dataset ID (needed to ensure item exists)
        langfuse_item_id: LangFuse dataset item ID
        input_vars: Input variables (persona, goal, constraints, etc.)
        
    Returns:
        Dict with run item details including 'id'
    """
    # Ensure the dataset item exists in eval_dataset_items
    dataset_item_id = _ensure_dataset_item(dataset_id, langfuse_item_id, input_vars)
    
    engine = _get_engine()
    
    with engine.connect() as conn:
        result = conn.execute(
            text("""
                INSERT INTO eval_run_items (
                    run_id,
                    dataset_item_id,
                    input_vars,
                    status
                ) VALUES (
                    :run_id,
                    :dataset_item_id,
                    :input_vars,
                    'queued'
                )
                RETURNING id, run_id, dataset_item_id, input_vars, status, created_at
            """),
            {
                "run_id": run_id,
                "dataset_item_id": dataset_item_id,
                "input_vars": json.dumps(input_vars),
            }
        )
        conn.commit()
        row = result.fetchone()
        
        return {
            "id": str(row[0]),
            "run_id": str(row[1]),
            "dataset_item_id": str(row[2]),
            "input_vars": row[3],
            "status": row[4],
            "created_at": row[5],
        }


def update_eval_run_item(
    run_item_id: str,
    output: Optional[str] = None,
    trace_id: Optional[str] = None,
    scores: Optional[Dict[str, Any]] = None,
    status: Optional[str] = None,
    error_message: Optional[str] = None,
    started_at: Optional[datetime] = None,
    completed_at: Optional[datetime] = None,
) -> bool:
    """
    Update an eval run item with output, scores, etc.
    
    Args:
        run_item_id: ID of the run item to update
        output: Generated transcript/output
        trace_id: LangFuse trace ID (stored in trace_id column)
        scores: Evaluator scores as nested JSON:
                {"evaluator_name": {"score": 0.85, "reasoning": "..."}, ...}
        status: New status (queued, running, completed, failed)
        error_message: Error message if failed
        started_at: When processing started
        completed_at: When processing completed
        
    Returns:
        True if update was successful
    """
    engine = _get_engine()
    
    # Build dynamic SET clause
    updates = []
    params = {"run_item_id": run_item_id}
    
    if output is not None:
        updates.append("output = :output")
        params["output"] = output
    if trace_id is not None:
        updates.append("trace_id = :trace_id")
        params["trace_id"] = trace_id
    if scores is not None:
        updates.append("scores = :scores")
        params["scores"] = json.dumps(scores)
    if status is not None:
        updates.append("status = :status")
        params["status"] = status
    if error_message is not None:
        updates.append("error_message = :error_message")
        params["error_message"] = error_message
    if started_at is not None:
        updates.append("started_at = :started_at")
        params["started_at"] = started_at
    if completed_at is not None:
        updates.append("completed_at = :completed_at")
        params["completed_at"] = completed_at
    
    # Always update updated_at
    updates.append("updated_at = NOW()")
    
    if not updates:
        return True
    
    query = f"UPDATE eval_run_items SET {', '.join(updates)} WHERE id = :run_item_id"
    
    with engine.connect() as conn:
        conn.execute(text(query), params)
        conn.commit()
        return True


def update_eval_run(
    run_id: str,
    status: Optional[str] = None,
    langfuse_run_id: Optional[str] = None,
    metrics: Optional[Dict[str, Any]] = None,
    completed_at: Optional[datetime] = None,
) -> bool:
    """
    Update an eval run with completion status, metrics, etc.
    
    Args:
        run_id: ID of the run to update
        status: New status (running, completed, failed)
        langfuse_run_id: LangFuse experiment/run ID
        metrics: Aggregate metrics for the run
        completed_at: When the run completed
        
    Returns:
        True if update was successful
    """
    engine = _get_engine()
    
    updates = []
    params = {"run_id": run_id}
    
    if status is not None:
        updates.append("status = :status")
        params["status"] = status
    if langfuse_run_id is not None:
        updates.append("langfuse_run_id = :langfuse_run_id")
        params["langfuse_run_id"] = langfuse_run_id
    if metrics is not None:
        updates.append("metrics = :metrics")
        params["metrics"] = json.dumps(metrics)
    if completed_at is not None:
        updates.append("completed_at = :completed_at")
        params["completed_at"] = completed_at
    
    updates.append("updated_at = NOW()")
    
    query = f"UPDATE eval_runs SET {', '.join(updates)} WHERE id = :run_id"
    
    with engine.connect() as conn:
        conn.execute(text(query), params)
        conn.commit()
        return True


def get_eval_runs(
    organization_id: str = DEFAULT_ORG_ID,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """
    Get recent eval runs from Supabase.
    
    Args:
        organization_id: Filter by organization
        limit: Maximum number of runs to return
        
    Returns:
        List of run dicts
    """
    engine = _get_engine()
    
    with engine.connect() as conn:
        result = conn.execute(
            text("""
                SELECT id, organization_id, dataset_id, prompt_name, prompt_version,
                       langfuse_run_id, status, config, metrics, metadata,
                       created_by_user_id, started_at, completed_at, created_at
                FROM eval_runs
                WHERE organization_id = :org_id
                ORDER BY created_at DESC
                LIMIT :limit
            """),
            {"org_id": organization_id, "limit": limit}
        )
        
        runs = []
        for row in result.fetchall():
            runs.append({
                "id": str(row[0]),
                "organization_id": str(row[1]),
                "dataset_id": str(row[2]),
                "prompt_name": row[3],
                "prompt_version": row[4],
                "langfuse_run_id": row[5],
                "status": row[6],
                "config": row[7],
                "metrics": row[8],
                "metadata": row[9],
                "created_by_user_id": str(row[10]) if row[10] else None,
                "started_at": row[11],
                "completed_at": row[12],
                "created_at": row[13],
            })
        return runs


def get_eval_run_items(run_id: str) -> List[Dict[str, Any]]:
    """
    Get all run items for a specific run.
    
    Args:
        run_id: Run ID to get items for
        
    Returns:
        List of run item dicts
    """
    engine = _get_engine()
    
    with engine.connect() as conn:
        result = conn.execute(
            text("""
                SELECT id, run_id, dataset_item_id, input_vars, output, scores,
                       status, trace_id, langfuse_trace_id, error_message,
                       started_at, completed_at, created_at
                FROM eval_run_items
                WHERE run_id = :run_id
                ORDER BY created_at ASC
            """),
            {"run_id": run_id}
        )
        
        items = []
        for row in result.fetchall():
            items.append({
                "id": str(row[0]),
                "run_id": str(row[1]),
                "dataset_item_id": str(row[2]),
                "input_vars": row[3],
                "output": row[4],
                "scores": row[5],
                "status": row[6],
                "trace_id": row[7],
                "langfuse_trace_id": row[8],
                "error_message": row[9],
                "started_at": row[10],
                "completed_at": row[11],
                "created_at": row[12],
            })
        return items


def add_persona_input_to_langfuse(
    dataset_name: str,
    input_data: Dict[str, Any],
    metadata: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Add a dataset item with a structured persona input dict.

    Used for the structured persona schema (name/title/age_range/etc.).
    """
    try:
        from evaluators.langfuse_evaluator_service import _get_langfuse_client

        client = _get_langfuse_client()
        if not client:
            logger.error("LangFuse client not available")
            return None

        dataset = client.get_dataset(dataset_name)
        if not dataset:
            logger.error(f"Dataset '{dataset_name}' not found in LangFuse")
            return None

        item = client.create_dataset_item(
            dataset_name=dataset_name,
            input=input_data,
            metadata=metadata or {},
        )

        item_id = getattr(item, "id", None) or (item.get("id") if isinstance(item, dict) else None)
        logger.info(f"Created structured persona item in LangFuse: {item_id}")

        return {
            "id": item_id,
            "input": input_data,
            "expected_output": None,
            "metadata": metadata or {},
        }
    except Exception as e:
        logger.error(f"Failed to add structured persona to LangFuse: {e}")
        return None


def create_langfuse_dataset(
    name: str,
    description: str = "",
    metadata: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """
    Create a new dataset in LangFuse.
    
    Args:
        name: Dataset name
        description: Dataset description
        metadata: Optional metadata
        
    Returns:
        LangFuse dataset ID if successful, None otherwise
    """
    try:
        from evaluators.langfuse_evaluator_service import _get_langfuse_client
        
        client = _get_langfuse_client()
        if not client:
            logger.error("LangFuse client not available")
            return None
        
        dataset = client.create_dataset(
            name=name,
            description=description,
            metadata=metadata or {"source": "evals_api"},
        )
        
        dataset_id = getattr(dataset, 'id', None) or (dataset.get('id') if isinstance(dataset, dict) else None)
        logger.info(f"Created dataset in LangFuse: {name} (ID: {dataset_id})")
        return dataset_id
        
    except Exception as e:
        logger.error(f"Failed to create LangFuse dataset: {e}")
        return None


def format_scores_for_storage(scores_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Format evaluator scores into the nested JSON structure for storage.
    
    Input format (from LangFuse):
        [{"name": "evaluator_name", "value": 0.85, "comment": "reasoning..."}, ...]
    
    Output format (for storage):
        {
            "evaluator_name": {
                "score": 0.85,
                "reasoning": "reasoning..."
            },
            ...
        }
    
    Args:
        scores_list: List of score dicts from LangFuse
        
    Returns:
        Nested dict with evaluator names as keys
    """
    formatted = {}
    
    for score in scores_list:
        name = score.get("name", "unknown")
        formatted[name] = {
            "score": score.get("value"),
            "reasoning": score.get("comment", ""),
        }
    
    return formatted
