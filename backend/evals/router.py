"""
Evaluation datasets and runs API.
"""

import asyncio
import logging
import os
import time
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete, select
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from auth.dependencies import get_auth_service, ensure_user_org_access
from auth.session_dependency import get_session
from auth.schemas import UserResponse
from db.models.eval_dataset import EvalDataset, EvalDatasetItem, EvalRun, EvalRunItem

logger = logging.getLogger(__name__)

from .schemas import (
    EvalDatasetCreate,
    EvalDatasetResponse,
    EvalDatasetListResponse,
    EvalDatasetItemBulkCreate,
    EvalDatasetItemListResponse,
    EvalDatasetSyncResponse,
    EvalRunCreate,
    EvalRunResponse,
    EvalRunListResponse,
    EvalRunItemListResponse,
    EvalRunItemResponse,
    EvalRunSyncResponse,
    EvalRunItemUpdateRequest,
    EvalRunUpdateRequest,
    # LangFuse direct schemas
    LangfuseDatasetResponse,
    LangfuseDatasetListResponse,
    LangfuseDatasetDetailResponse,
    LangfuseDatasetItemResponse,
    LangfuseDatasetCreateRequest,
    LangfuseDatasetCreateResponse,
    LangfusePromptResponse,
    LangfusePromptListResponse,
    PersonaGenerateRequest,
    PersonaGenerateResponse,
    GeneratedPersona,
    ExperimentRunRequest,
    ExperimentResultsResponse,
    ExperimentItemResult,
    SalesAgentResponse,
    SalesAgentListResponse,
    TraceScoresResponse,
    TraceScoreDetail,
    TraceScoreTriggerRequest,
    TraceScoreTriggerResponse,
    TraceScoreTriggerTraceResult,
    ExperimentScoresRequest,
    ExperimentScoresResponse,
    ResolveToolCallRequest,
    ResolveToolCallResponse,
    DatasetItemUpdateRequest,
    LangfuseDeleteResponse,
)
from .langfuse_score_service import LangfuseScoreService
from .services import EvalService

router = APIRouter(prefix="/api/evals", tags=["Evaluations"])
_eval_bearer = HTTPBearer(auto_error=False)

async def _get_eval_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_eval_bearer),
    auth_service=Depends(get_auth_service),
) -> UserResponse:
    if not credentials:
        if os.getenv("EVALS_ALLOW_UNAUTH", "false").lower() == "true":
            return None
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = credentials.credentials
    session_info = await auth_service.validate_session_token(token)
    if not session_info:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await auth_service.get_current_user(token)


def _extract_org_id_from_metadata(metadata: object) -> str | None:
    """Extract organization_id from Langfuse metadata payload."""
    if isinstance(metadata, dict):
        org_val = metadata.get("organization_id")
        if org_val is None:
            return None
        return str(org_val)
    return None


def _resolve_actor_user_id(
    request_user_id: str | None,
    current_user: UserResponse,
) -> str | None:
    """
    Resolve actor user id with auth-first priority.

    Priority:
    1. Authenticated user id
    2. Explicit request user id
    """
    if getattr(current_user, "id", None):
        return str(current_user.id)

    cleaned = (request_user_id or "").strip()
    if cleaned:
        return cleaned

    return None


def _is_langfuse_deleted_metadata(metadata: object) -> bool:
    return isinstance(metadata, dict) and bool(metadata.get("_deleted"))


def _is_langfuse_not_found_error(exc: Exception) -> bool:
    text = str(exc or "").lower()
    return "not found" in text or "404" in text


async def _call_langfuse_in_thread(
    operation_name: str,
    call_fn,
    *args,
    **kwargs,
):
    from evaluators.langfuse_evaluator_service import _call_langfuse_with_retry

    return await asyncio.to_thread(
        _call_langfuse_with_retry,
        operation_name,
        call_fn,
        *args,
        **kwargs,
    )


async def _fetch_langfuse_dataset(
    client,
    name: str,
):
    try:
        return await _call_langfuse_in_thread(
            "langfuse.get_dataset",
            client.get_dataset,
            name,
        )
    except Exception as exc:
        if _is_langfuse_not_found_error(exc):
            return None
        raise


async def _get_local_eval_dataset(
    session: AsyncSession,
    organization_id: str,
    name: str,
) -> EvalDataset | None:
    return (
        await session.execute(
            select(EvalDataset).where(
                EvalDataset.organization_id == organization_id,
                EvalDataset.name == name,
            )
        )
    ).scalar_one_or_none()


async def _get_local_eval_dataset_item(
    session: AsyncSession,
    item_id: str,
    dataset_id=None,
) -> EvalDatasetItem | None:
    query = select(EvalDatasetItem).where(EvalDatasetItem.langfuse_item_id == item_id)
    if dataset_id is not None:
        query = query.where(EvalDatasetItem.dataset_id == dataset_id)
    return (await session.execute(query)).scalar_one_or_none()


async def _dataset_item_has_run_references(
    session: AsyncSession,
    dataset_item_id,
) -> bool:
    result = await session.execute(
        select(EvalRunItem.id).where(EvalRunItem.dataset_item_id == dataset_item_id).limit(1)
    )
    return result.scalar_one_or_none() is not None


async def _delete_local_dataset_records(
    session: AsyncSession,
    local_dataset: EvalDataset | None,
) -> None:
    if not local_dataset:
        return

    run_ids_result = await session.execute(
        select(EvalRun.id).where(EvalRun.dataset_id == local_dataset.id)
    )
    run_ids = [r[0] for r in run_ids_result.all()]
    if run_ids:
        await session.execute(
            delete(EvalRunItem).where(EvalRunItem.run_id.in_(run_ids))
        )
        await session.execute(
            delete(EvalRun).where(EvalRun.dataset_id == local_dataset.id)
        )

    await session.execute(
        delete(EvalDatasetItem).where(EvalDatasetItem.dataset_id == local_dataset.id)
    )
    await session.execute(
        delete(EvalDataset).where(EvalDataset.id == local_dataset.id)
    )


async def _upsert_local_eval_dataset(
    session: AsyncSession,
    organization_id: str,
    name: str,
    description: str | None,
    metadata: dict | None,
    langfuse_dataset_id: str | None,
    actor_user_id: str | None = None,
) -> EvalDataset:
    """Mirror a Langfuse dataset into local eval_datasets table."""
    dataset = None

    if langfuse_dataset_id:
        result = await session.execute(
            select(EvalDataset).where(
                EvalDataset.organization_id == organization_id,
                EvalDataset.langfuse_dataset_id == langfuse_dataset_id,
            )
        )
        dataset = result.scalar_one_or_none()

    if dataset is None:
        result = await session.execute(
            select(EvalDataset).where(
                EvalDataset.organization_id == organization_id,
                EvalDataset.name == name,
            )
        )
        dataset = result.scalar_one_or_none()

    if dataset is None:
        dataset = EvalDataset(
            organization_id=organization_id,
            name=name,
            description=description,
            prompt_name="langfuse-dataset",
            input_schema={"persona": "string", "goal": "string", "constraints": "string"},
            output_schema=None,
            langfuse_dataset_id=langfuse_dataset_id,
            extra_metadata=metadata or {},
            created_by_user_id=actor_user_id,
            updated_by_user_id=actor_user_id,
        )
        session.add(dataset)
    else:
        dataset.description = description
        dataset.langfuse_dataset_id = langfuse_dataset_id or dataset.langfuse_dataset_id
        dataset.extra_metadata = metadata or dataset.extra_metadata
        if actor_user_id:
            dataset.updated_by_user_id = actor_user_id

    await session.flush()
    return dataset


async def _upsert_local_eval_dataset_item(
    session: AsyncSession,
    dataset_id: str,
    input_vars: dict,
    expected_output: str | None,
    metadata: dict | None,
    langfuse_item_id: str | None,
    order_index: int | None = None,
    actor_user_id: str | None = None,
) -> EvalDatasetItem:
    """Mirror a Langfuse dataset item into local eval_dataset_items table."""
    item = None
    if langfuse_item_id:
        result = await session.execute(
            select(EvalDatasetItem).where(
                EvalDatasetItem.dataset_id == dataset_id,
                EvalDatasetItem.langfuse_item_id == langfuse_item_id,
            )
        )
        item = result.scalar_one_or_none()

    if item is None:
        item = EvalDatasetItem(
            dataset_id=dataset_id,
            input_vars=input_vars,
            expected_output=expected_output,
            langfuse_item_id=langfuse_item_id,
            extra_metadata=metadata or {},
            order_index=order_index,
            created_by_user_id=actor_user_id,
            updated_by_user_id=actor_user_id,
        )
        session.add(item)
    else:
        item.input_vars = input_vars
        if expected_output is not None:
            item.expected_output = expected_output
        if metadata is not None:
            item.extra_metadata = metadata
        if order_index is not None:
            item.order_index = order_index
        if actor_user_id:
            item.updated_by_user_id = actor_user_id

    await session.flush()
    return item


@router.post("/datasets", response_model=EvalDatasetResponse, status_code=status.HTTP_201_CREATED)
async def create_dataset(
    request: EvalDatasetCreate,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    try:
        return await service.create_dataset(request, current_user)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception:
        logger.exception("Failed to create eval dataset")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to create dataset")


@router.get("/datasets", response_model=EvalDatasetListResponse)
async def list_datasets(
    organization_id: str = Query(..., description="Organization ID"),
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    try:
        datasets = await service.list_datasets(organization_id, current_user)
        return EvalDatasetListResponse(datasets=datasets, total=len(datasets))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except Exception:
        logger.exception("Failed to list eval datasets for org %s", organization_id)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to list datasets")


@router.get("/datasets/{dataset_id}", response_model=EvalDatasetResponse)
async def get_dataset(
    dataset_id: str,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    dataset = await service.get_dataset(dataset_id, current_user)
    if not dataset:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found")
    return dataset


@router.post("/datasets/{dataset_id}/sync", response_model=EvalDatasetSyncResponse)
async def sync_dataset(
    dataset_id: str,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    try:
        result = await service.sync_dataset_to_langfuse(dataset_id, current_user)
        return EvalDatasetSyncResponse(**result)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception:
        logger.exception("Failed to sync eval dataset %s to Langfuse", dataset_id)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to sync dataset")


@router.post("/datasets/{dataset_id}/items", response_model=EvalDatasetItemListResponse, status_code=status.HTTP_201_CREATED)
async def create_dataset_items(
    dataset_id: str,
    request: EvalDatasetItemBulkCreate,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    try:
        items = await service.create_dataset_items(dataset_id, request, current_user)
        return EvalDatasetItemListResponse(items=items, total=len(items))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception:
        logger.exception("Failed to create eval dataset items for dataset %s", dataset_id)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to create dataset items")


@router.get("/datasets/{dataset_id}/items", response_model=EvalDatasetItemListResponse)
async def list_dataset_items(
    dataset_id: str,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    try:
        items = await service.list_dataset_items(dataset_id, current_user)
        return EvalDatasetItemListResponse(items=items, total=len(items))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception:
        logger.exception("Failed to list eval dataset items for dataset %s", dataset_id)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to list dataset items")


@router.post("/runs", response_model=EvalRunResponse, status_code=status.HTTP_201_CREATED)
async def create_run(
    request: EvalRunCreate,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    try:
        return await service.create_run(request, current_user)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception:
        logger.exception("Failed to create eval run for org %s", request.organization_id)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to create run")


@router.get("/runs", response_model=EvalRunListResponse)
async def list_runs(
    organization_id: str = Query(..., description="Organization ID"),
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    try:
        runs = await service.list_runs(organization_id, current_user)
        return EvalRunListResponse(runs=runs, total=len(runs))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except Exception as e:
        logger.exception(f"Failed to list runs for org {organization_id}: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to list runs: {str(e)}")


@router.get("/runs/{run_id}", response_model=EvalRunResponse)
async def get_run(
    run_id: str,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    run = await service.get_run(run_id, current_user)
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    return run


@router.patch("/runs/{run_id}", response_model=EvalRunResponse)
async def update_run(
    run_id: str,
    request: EvalRunUpdateRequest,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    """
    Update an eval run (status, langfuse_run_id, etc).
    
    Used to update run status after experiment completion or failure.
    """
    service = EvalService(session)
    try:
        return await service.update_run(run_id, request, current_user)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception:
        logger.exception("Failed to update eval run %s", run_id)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to update run")


@router.post("/runs/{run_id}/sync", response_model=EvalRunSyncResponse)
async def sync_run(
    run_id: str,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    try:
        run = await service.sync_run_to_langfuse(run_id, current_user)
        return EvalRunSyncResponse(run=run)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception:
        logger.exception("Failed to sync eval run %s to Langfuse", run_id)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to sync run")


@router.post("/runs/{run_id}/execute", response_model=EvalRunResponse)
async def execute_run(
    run_id: str,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    try:
        return await service.execute_run(run_id, current_user)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception:
        logger.exception("Failed to execute eval run %s", run_id)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to execute run")


@router.get("/runs/{run_id}/items", response_model=EvalRunItemListResponse)
async def list_run_items(
    run_id: str,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    service = EvalService(session)
    try:
        items = await service.list_run_items(run_id, current_user)
        return EvalRunItemListResponse(items=items, total=len(items))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception:
        logger.exception("Failed to list run items for run %s", run_id)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to list run items")


# ============================================================================
# LangFuse Direct API Endpoints
# These endpoints provide direct access to LangFuse without DB persistence
# ============================================================================

@router.get("/langfuse/datasets", response_model=LangfuseDatasetListResponse)
async def list_langfuse_datasets(
    organization_id: str = Query(..., min_length=1, description="Organization ID"),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    List all datasets directly from LangFuse.

    Returns a list of all datasets available in LangFuse with their
    metadata, without syncing to the local database. Each dataset's
    ``analysis_status`` field reflects whether an auto-triggered
    experiment batch or knowledge-gap run is still in flight for it
    (``"analyzing"``) or not (``"ready"``).
    """
    try:
        ensure_user_org_access(current_user, organization_id)
        from evaluators.langfuse_evaluator_service import _get_langfuse_client, list_datasets

        datasets = await asyncio.to_thread(list_datasets)
        datasets = [
            d for d in datasets
            if _extract_org_id_from_metadata(d.get("metadata")) == organization_id
        ]

        async def hydrate_dataset_item_count(dataset_info: dict) -> None:
            dataset_name = dataset_info.get("name")
            if not dataset_name or dataset_info.get("item_count") is not None:
                return
            try:
                hydrated_dataset = await _fetch_langfuse_dataset(client, dataset_name)
                if hydrated_dataset is None:
                    logger.warning(
                        "Langfuse dataset list returned %s for org %s, but detail hydration returned none",
                        dataset_name,
                        organization_id,
                    )
                    return
                dataset_info["item_count"] = len(getattr(hydrated_dataset, "items", []) or [])
            except Exception:
                logger.warning(
                    "Failed to hydrate Langfuse dataset item_count for org %s dataset %s",
                    organization_id,
                    dataset_name,
                    exc_info=True,
                )

        datasets_needing_item_counts = [
            d for d in datasets if d.get("item_count") is None and d.get("name")
        ]
        client = _get_langfuse_client() if datasets_needing_item_counts else None
        if client and datasets_needing_item_counts:
            await asyncio.gather(
                *(hydrate_dataset_item_count(d) for d in datasets_needing_item_counts)
            )
        elif datasets_needing_item_counts:
            logger.warning(
                "Langfuse client unavailable while hydrating dataset item counts for org %s",
                organization_id,
            )

        # Derive per-dataset analysis status. Two indexed reads against
        # already-existing tables — no schema changes, no extra round-trips
        # per dataset. "Analyzing" iff the dataset name is referenced by an
        # in-flight EvalSimulationBatch OR a simulated KnowledgeGapAnalysisRun
        # whose source_batch references that dataset.
        analyzing_names: set[str] = set()
        candidate_names = [d.get("name") for d in datasets if d.get("name")]
        if candidate_names:
            from db.postgres.postgres_session import get_postgres_session
            from db.models.eval_dataset import EvalSimulationBatch
            from db.models.knowledge_gap import KnowledgeGapAnalysisRun

            try:
                async with get_postgres_session() as analysis_session:
                    # In-flight experiment batches for this org
                    batch_rows = await analysis_session.execute(
                        select(EvalSimulationBatch.dataset_names).where(
                            EvalSimulationBatch.organization_id == organization_id,
                            EvalSimulationBatch.status.in_(("pending", "running")),
                        )
                    )
                    for row in batch_rows.all():
                        for n in (row[0] or []):
                            if n in candidate_names:
                                analyzing_names.add(n)

                    # In-flight simulated KG runs joined back to their batch
                    kg_rows = await analysis_session.execute(
                        select(EvalSimulationBatch.dataset_names)
                        .join(
                            KnowledgeGapAnalysisRun,
                            KnowledgeGapAnalysisRun.source_batch_id
                            == EvalSimulationBatch.id,
                        )
                        .where(
                            KnowledgeGapAnalysisRun.organization_id == organization_id,
                            KnowledgeGapAnalysisRun.source_type == "simulated",
                            KnowledgeGapAnalysisRun.status.in_(("pending", "running")),
                        )
                    )
                    for row in kg_rows.all():
                        for n in (row[0] or []):
                            if n in candidate_names:
                                analyzing_names.add(n)
            except Exception:
                # Status derivation is best-effort. If it fails, fall back to
                # "ready" for everything — better than failing the whole list.
                logger.warning(
                    "Failed to derive analysis_status for org %s; "
                    "defaulting all datasets to 'ready'",
                    organization_id, exc_info=True,
                )
                analyzing_names = set()

        for d in datasets:
            d["analysis_status"] = (
                "analyzing" if d.get("name") in analyzing_names else "ready"
            )

        return LangfuseDatasetListResponse(
            datasets=[LangfuseDatasetResponse(**d) for d in datasets],
            total=len(datasets)
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to fetch Langfuse datasets for org %s", organization_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch LangFuse datasets: {str(e)}"
        )


@router.post("/langfuse/datasets", response_model=LangfuseDatasetCreateResponse)
async def create_langfuse_dataset(
    request: LangfuseDatasetCreateRequest,
    session: AsyncSession = Depends(get_session),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    Create a new dataset in LangFuse.
    
    Creates a dataset that can then have personas/items added to it.
    The dataset is created directly in LangFuse.
    
    Args:
        request: Dataset creation request with name, description, metadata
        
    Returns:
        Created dataset info with ID
    """
    try:
        ensure_user_org_access(current_user, str(request.organization_id))
        from evaluators.eval_db_service import create_langfuse_dataset as create_dataset
        
        metadata = dict(request.metadata or {})
        metadata["organization_id"] = request.organization_id
        actor_user_id = _resolve_actor_user_id(request.user_id, current_user)

        result = create_dataset(
            name=request.name,
            description=request.description or "",
            metadata=metadata,
        )
        
        if not result:
            return LangfuseDatasetCreateResponse(
                success=False,
                dataset_id=None,
                name=request.name,
                message="Failed to create dataset in LangFuse"
            )

        await _upsert_local_eval_dataset(
            session=session,
            organization_id=request.organization_id,
            name=request.name,
            description=request.description or "",
            metadata=metadata,
            langfuse_dataset_id=result,
            actor_user_id=actor_user_id,
        )
        await session.commit()
        
        return LangfuseDatasetCreateResponse(
            success=True,
            dataset_id=result,
            name=request.name,
            message=f"Dataset '{request.name}' created successfully"
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to create Langfuse dataset for org %s", request.organization_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create dataset: {str(e)}"
        )


@router.get("/builtin-evaluators")
async def list_builtin_evaluators(
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    List built-in evaluator names.
    
    Returns the names of built-in evaluators that are defined in the codebase,
    separate from LangFuse evaluators.
    """
    try:
        from evaluators.custom_evaluators import EVALUATOR_PROMPTS
        evaluator_names = list(EVALUATOR_PROMPTS.keys())
        return {"evaluators": evaluator_names, "total": len(evaluator_names)}
    except ImportError:
        return {"evaluators": [], "total": 0}
    except Exception as e:
        logger.exception("Failed to list built-in evaluators")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list builtin evaluators: {str(e)}"
        )


@router.get("/langfuse/datasets/{name}", response_model=LangfuseDatasetDetailResponse)
async def get_langfuse_dataset(
    name: str,
    organization_id: str = Query(..., min_length=1, description="Organization ID"),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    Get a specific dataset from LangFuse with all its items.
    
    Args:
        name: The dataset name in LangFuse
        
    Returns:
        Dataset info with all items
    """
    try:
        ensure_user_org_access(current_user, organization_id)
        from evaluators.langfuse_evaluator_service import get_dataset
        dataset = get_dataset(name)
        if not dataset:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset '{name}' not found in LangFuse"
            )

        dataset_org = _extract_org_id_from_metadata(getattr(dataset, "metadata", {}))
        if dataset_org != organization_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset '{name}' not found for organization"
            )
        
        # Convert dataset items to response format
        items = []
        for item in dataset.items:
            created = getattr(item, 'created_at', None)
            updated = getattr(item, 'updated_at', None)
            items.append(LangfuseDatasetItemResponse(
                id=item.id,
                input=getattr(item, 'input', {}),
                expected_output=getattr(item, 'expected_output', None),
                metadata=getattr(item, 'metadata', {}),
                status=getattr(item, 'status', None),
                created_at=str(created) if created else None,
                updated_at=str(updated) if updated else None,
            ))
        
        return LangfuseDatasetDetailResponse(
            id=getattr(dataset, 'id', None),
            name=dataset.name,
            description=getattr(dataset, 'description', None),
            metadata=getattr(dataset, 'metadata', {}),
            items=items,
            item_count=len(items)
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to fetch Langfuse dataset %s for org %s", name, organization_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch dataset: {str(e)}"
        )


@router.get("/langfuse/datasets/{name}/items/{item_id}", response_model=LangfuseDatasetItemResponse)
async def get_langfuse_dataset_item(
    name: str,
    item_id: str,
    organization_id: str = Query(..., min_length=1, description="Organization ID"),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """Get a single item from a LangFuse dataset by item ID."""
    try:
        ensure_user_org_access(current_user, organization_id)
        from evaluators.langfuse_evaluator_service import get_dataset

        dataset = get_dataset(name)
        if not dataset:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset '{name}' not found in LangFuse",
            )

        dataset_org = _extract_org_id_from_metadata(getattr(dataset, "metadata", {}))
        if dataset_org != organization_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset '{name}' not found for organization",
            )

        for item in dataset.items:
            if item.id == item_id:
                created = getattr(item, "created_at", None)
                updated = getattr(item, "updated_at", None)
                return LangfuseDatasetItemResponse(
                    id=item.id,
                    input=getattr(item, "input", {}),
                    expected_output=getattr(item, "expected_output", None),
                    metadata=getattr(item, "metadata", {}),
                    status=getattr(item, "status", None),
                    created_at=str(created) if created else None,
                    updated_at=str(updated) if updated else None,
                )

        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Item '{item_id}' not found in dataset '{name}'",
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to fetch item %s from dataset %s", item_id, name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch dataset item: {str(e)}",
        )


@router.patch("/langfuse/datasets/{name}/items/{item_id}", response_model=LangfuseDatasetItemResponse)
async def update_langfuse_dataset_item(
    name: str,
    item_id: str,
    request: DatasetItemUpdateRequest,
    organization_id: str = Query(..., min_length=1, description="Organization ID"),
    session: AsyncSession = Depends(get_session),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    Update a dataset item's input in Langfuse (source of truth) and sync to local DB.

    Uses the Langfuse SDK ``create_dataset_item(id=...)`` upsert semantics.
    """

    try:
        ensure_user_org_access(current_user, organization_id)
        from evaluators.langfuse_evaluator_service import get_dataset, _get_langfuse_client

        dataset = get_dataset(name)
        if not dataset:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset '{name}' not found in LangFuse",
            )

        dataset_org = _extract_org_id_from_metadata(getattr(dataset, "metadata", {}))
        if dataset_org != organization_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset '{name}' not found for organization",
            )

        # Verify the item exists
        item_exists = any(item.id == item_id for item in dataset.items)
        if not item_exists:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Item '{item_id}' not found in dataset '{name}'",
            )

        # Upsert in Langfuse (source of truth)
        client = _get_langfuse_client()
        if not client:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Langfuse client unavailable",
            )

        updated_lf_item = client.create_dataset_item(
            id=item_id,
            dataset_name=name,
            input=request.input,
        )

        # Sync to local DB
        actor_user_id = _resolve_actor_user_id(None, current_user)
        local_dataset = await _upsert_local_eval_dataset(
            session=session,
            organization_id=organization_id,
            name=name,
            description=getattr(dataset, "description", None),
            metadata=getattr(dataset, "metadata", {}) or {},
            langfuse_dataset_id=getattr(dataset, "id", None),
            actor_user_id=actor_user_id,
        )
        await _upsert_local_eval_dataset_item(
            session=session,
            dataset_id=str(local_dataset.id),
            input_vars=request.input,
            expected_output=None,
            metadata=None,
            langfuse_item_id=item_id,
            actor_user_id=actor_user_id,
        )
        await session.commit()

        created = getattr(updated_lf_item, "created_at", None)
        updated = getattr(updated_lf_item, "updated_at", None)
        return LangfuseDatasetItemResponse(
            id=getattr(updated_lf_item, "id", item_id),
            input=getattr(updated_lf_item, "input", request.input),
            expected_output=getattr(updated_lf_item, "expected_output", None),
            metadata=getattr(updated_lf_item, "metadata", None),
            status=getattr(updated_lf_item, "status", None),
            created_at=str(created) if created else None,
            updated_at=str(updated) if updated else None,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to update item %s in dataset %s", item_id, name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update dataset item: {str(e)}",
        )


@router.delete("/langfuse/datasets/{name}/items/{item_id}", response_model=LangfuseDeleteResponse)
async def delete_langfuse_dataset_item(
    name: str,
    item_id: str,
    organization_id: str = Query(..., min_length=1, description="Organization ID"),
    session: AsyncSession = Depends(get_session),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    Delete a single item from a Langfuse dataset and remove its local DB record.
    """

    try:
        ensure_user_org_access(current_user, organization_id)
        from evaluators.langfuse_evaluator_service import _get_langfuse_client

        client = _get_langfuse_client()
        if not client:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Langfuse client unavailable",
            )

        local_dataset = await _get_local_eval_dataset(session, organization_id, name)
        local_item = await _get_local_eval_dataset_item(
            session,
            item_id,
            dataset_id=getattr(local_dataset, "id", None),
        )
        if local_item and await _dataset_item_has_run_references(session, local_item.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Item '{item_id}' cannot be deleted because it is referenced by "
                    "existing evaluation runs"
                ),
            )

        dataset = await _fetch_langfuse_dataset(client, name)
        item_exists_remotely = False
        if dataset:
            dataset_metadata = getattr(dataset, "metadata", {}) or {}
            dataset_org = _extract_org_id_from_metadata(dataset_metadata)
            if dataset_org != organization_id:
                if not _is_langfuse_deleted_metadata(dataset_metadata) or local_dataset is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Dataset '{name}' not found for organization",
                    )
            else:
                item_exists_remotely = any(item.id == item_id for item in (dataset.items or []))

        if not item_exists_remotely and local_item is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Item '{item_id}' not found in dataset '{name}'",
            )

        if item_exists_remotely:
            await _call_langfuse_in_thread(
                "langfuse.dataset_items.delete",
                client.api.dataset_items.delete,
                id=item_id,
            )

        # Delete from local DB
        await session.execute(
            delete(EvalDatasetItem).where(EvalDatasetItem.langfuse_item_id == item_id)
        )
        await session.commit()

        return LangfuseDeleteResponse(
            success=True,
            message=f"Item '{item_id}' deleted from dataset '{name}'",
            items_deleted=1,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to delete item %s from dataset %s", item_id, name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete dataset item: {str(e)}",
        )


@router.delete("/langfuse/datasets/{name}", response_model=LangfuseDeleteResponse)
async def delete_langfuse_dataset(
    name: str,
    organization_id: str = Query(..., min_length=1, description="Organization ID"),
    session: AsyncSession = Depends(get_session),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    Delete a Langfuse dataset by removing all its items, overwriting metadata
    to strip org ownership, and cleaning up local DB records.

    Langfuse does not expose a public API for deleting datasets, so this
    approach makes the dataset invisible to all org-scoped queries.
    """

    try:
        ensure_user_org_access(current_user, organization_id)
        from evaluators.langfuse_evaluator_service import _get_langfuse_client

        client = _get_langfuse_client()
        if not client:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Langfuse client unavailable",
            )

        local_dataset = await _get_local_eval_dataset(session, organization_id, name)
        dataset = await _fetch_langfuse_dataset(client, name)

        item_ids: list[str] = []
        remote_dataset_already_hidden = False
        if dataset is None:
            if local_dataset is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Dataset '{name}' not found in LangFuse",
                )
            remote_dataset_already_hidden = True
        else:
            dataset_metadata = getattr(dataset, "metadata", {}) or {}
            dataset_org = _extract_org_id_from_metadata(dataset_metadata)
            if dataset_org != organization_id:
                if not _is_langfuse_deleted_metadata(dataset_metadata) or local_dataset is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Dataset '{name}' not found for organization",
                    )
                remote_dataset_already_hidden = True
            else:
                items = dataset.items or []
                item_ids = [item.id for item in items if item.id]

        if not remote_dataset_already_hidden:
            if item_ids:
                item_delete_results = await asyncio.gather(
                    *[
                        _call_langfuse_in_thread(
                            "langfuse.dataset_items.delete",
                            client.api.dataset_items.delete,
                            id=iid,
                        )
                        for iid in item_ids
                    ],
                    return_exceptions=True,
                )
                item_delete_errors = [str(err) for err in item_delete_results if isinstance(err, Exception)]
                if item_delete_errors:
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail=(
                            "Failed to delete one or more Langfuse dataset items: "
                            + "; ".join(item_delete_errors[:3])
                        ),
                    )

            runs_response = await _call_langfuse_in_thread(
                "langfuse.datasets.get_runs",
                client.api.datasets.get_runs,
                dataset_name=name,
            )
            run_names = [r.name for r in (runs_response.data or []) if r.name]
            if run_names:
                run_delete_results = await asyncio.gather(
                    *[
                        _call_langfuse_in_thread(
                            "langfuse.datasets.delete_run",
                            client.api.datasets.delete_run,
                            dataset_name=name,
                            run_name=run_name,
                        )
                        for run_name in run_names
                    ],
                    return_exceptions=True,
                )
                run_delete_errors = [str(err) for err in run_delete_results if isinstance(err, Exception)]
                if run_delete_errors:
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail=(
                            "Failed to delete one or more Langfuse dataset runs: "
                            + "; ".join(run_delete_errors[:3])
                        ),
                    )

            await _call_langfuse_in_thread(
                "langfuse.create_dataset",
                client.create_dataset,
                name=name,
                metadata={"_deleted": True},
            )

        await _delete_local_dataset_records(session, local_dataset)

        await session.commit()

        return LangfuseDeleteResponse(
            success=True,
            message=f"Dataset '{name}' deleted successfully",
            items_deleted=len(item_ids),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to delete dataset %s", name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete dataset: {str(e)}",
        )


@router.post("/datasets/generate", response_model=PersonaGenerateResponse)
async def generate_dataset_personas(
    request: PersonaGenerateRequest,
    session: AsyncSession = Depends(get_session),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    Generate personas using AI and add them to a LangFuse dataset.
    
    This endpoint uses Gemini to generate varied customer personas based on
    few-shot examples. The personas are then automatically added to the 
    specified LangFuse dataset (created if it doesn't exist).
    
    Args:
        request: Generation request with dataset name and persona count
                 
    Returns:
        PersonaGenerateResponse with created personas
    """
    from .services import (
        generate_personas_with_gemini,
        gather_persona_generation_interviewer_context,
    )
    from evaluators.eval_db_service import (
        create_langfuse_dataset,
        add_persona_input_to_langfuse,
    )

    org_id = request.organization_id
    ensure_user_org_access(current_user, org_id)
    user_id = _resolve_actor_user_id(
        request_user_id=request.user_id,
        current_user=current_user,
    )

    try:
        interviewer_context = await gather_persona_generation_interviewer_context(
            session=session,
            organization_id=org_id,
        )

        # Targeted populations carry user guidance; representative ones don't.
        user_description = (request.description or "").strip() if request.population_kind == "targeted" else ""

        # Step 1: Generate structured personas using Gemini (validated against GeneratedPersona)
        generated_personas = generate_personas_with_gemini(
            num_personas=request.num_personas,
            dataset_name=request.dataset_name,
            interviewer_context=interviewer_context,
            user_description=user_description,
        )

        if not generated_personas:
            return PersonaGenerateResponse(
                success=False,
                dataset_name=request.dataset_name,
                message="No personas generated by AI",
            )

        # Persist user guidance + kind on the dataset so the UI can label/recall later.
        dataset_description = (
            user_description
            or f"AI-generated evaluation dataset with {len(generated_personas)} personas"
        )
        dataset_metadata = {
            "generated_by": "gemini",
            "organization_id": org_id,
            "user_id": user_id,
            "has_interviewer_context": bool(interviewer_context),
            "population_kind": request.population_kind,
        }
        if user_description:
            dataset_metadata["user_description"] = user_description

        # Step 2: Create or get the dataset in LangFuse
        dataset_id = create_langfuse_dataset(
            name=request.dataset_name,
            description=dataset_description,
            metadata=dataset_metadata,
        )

        local_dataset = await _upsert_local_eval_dataset(
            session=session,
            organization_id=org_id,
            name=request.dataset_name,
            description=dataset_description,
            metadata=dataset_metadata,
            langfuse_dataset_id=dataset_id,
            actor_user_id=user_id,
        )

        # Step 3: Add each persona to the dataset using its full structured input
        created_items: list[GeneratedPersona] = []
        for persona in generated_personas:
            input_data = persona.model_dump()
            result = add_persona_input_to_langfuse(
                dataset_name=request.dataset_name,
                input_data=input_data,
                metadata={},
            )
            if result:
                await _upsert_local_eval_dataset_item(
                    session=session,
                    dataset_id=str(local_dataset.id),
                    input_vars=result.get("input", {}),
                    expected_output=result.get("expected_output"),
                    metadata=result.get("metadata", {}),
                    langfuse_item_id=result.get("id"),
                    actor_user_id=user_id,
                )
                created_items.append(persona)

        await session.commit()

        return PersonaGenerateResponse(
            success=True,
            dataset_id=dataset_id,
            dataset_name=request.dataset_name,
            items_created=len(created_items),
            items=created_items,
            message=f"Successfully generated and added {len(created_items)} personas to dataset '{request.dataset_name}'",
        )

    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        logger.exception(f"Failed to generate personas: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to generate personas: {str(e)}"
        )


@router.get("/langfuse/prompts", response_model=LangfusePromptListResponse)
async def list_langfuse_prompts(
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    List all prompts from LangFuse.
    
    Returns all prompts including system prompts and evaluator prompts.
    """
    try:
        from evaluators.langfuse_evaluator_service import list_prompts
        prompts = list_prompts()
        return LangfusePromptListResponse(
            prompts=[LangfusePromptResponse(**p) for p in prompts],
            total=len(prompts)
        )
    except Exception as e:
        logger.exception("Failed to fetch Langfuse prompts")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch prompts: {str(e)}"
        )


@router.get("/langfuse/evaluators", response_model=LangfusePromptListResponse)
async def list_langfuse_evaluators(
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    List evaluator prompts from LangFuse.
    
    Returns only prompts that are configured as evaluators
    (identified by name containing 'evaluator', 'eval', 'scorer', 'judge'
    or having an 'evaluator' label).
    """
    try:
        from evaluators.langfuse_evaluator_service import get_evaluator_prompts
        evaluators = get_evaluator_prompts()
        return LangfusePromptListResponse(
            prompts=[LangfusePromptResponse(**e) for e in evaluators],
            total=len(evaluators)
        )
    except Exception as e:
        logger.exception("Failed to fetch Langfuse evaluators")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch evaluators: {str(e)}"
        )


# ============================================================================
# Sales Agents Endpoints
# ============================================================================

@router.get("/sales-agents", response_model=SalesAgentListResponse)
async def list_sales_agents(
    organization_id: str = Query(..., min_length=1, description="Organization ID"),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    List all available sales agents for evaluation.
    
    Returns sales agents that can be used as targets for experiment runs.
    """
    try:
        ensure_user_org_access(current_user, organization_id)
        from evaluators.sync_sales_agent_loader import get_sales_agent_by_org as get_agents_by_org
        agents = get_agents_by_org(organization_id)
        return SalesAgentListResponse(
            agents=[SalesAgentResponse(
                id=str(a.get("id", "")),
                name=a.get("name", ""),
                organization_id=str(a.get("organization_id", "")),
                agent_name=a.get("agent_name"),
                company_name=a.get("company_name"),
                description=a.get("description"),
                is_active=a.get("is_active", True),
            ) for a in agents],
            total=len(agents)
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to list sales agents for org %s", organization_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch sales agents: {str(e)}"
        )


# ============================================================================
# Experiment Execution Endpoints
# ============================================================================

@router.post("/experiments/run", response_model=ExperimentResultsResponse)
async def execute_experiment(
    request: ExperimentRunRequest,
    session: AsyncSession = Depends(get_session),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    Execute an experiment on a LangFuse dataset.
    
    This endpoint runs the experiment synchronously, which may take
    several minutes depending on dataset size. For async execution,
    use POST /runs with execute=true.
    
    The experiment will:
    1. Load the sales agent and build its prompt
    2. Load the specified dataset from LangFuse
    3. Generate transcripts for each dataset item
    4. Return results with trace IDs for custom scoring
    5. Persist results to eval_runs and eval_run_items tables
    
    Args:
        request: Experiment configuration including dataset name,
                 experiment name, sales agent ID, and evaluator settings
    """
    from datetime import datetime, timezone
    from sqlalchemy import select
    from db.models.eval_dataset import EvalDataset, EvalDatasetItem, EvalRun, EvalRunItem
    
    db_run_id = None
    
    try:
        ensure_user_org_access(current_user, str(request.organization_id))
        from evaluators.langfuse_evaluator_service import run_experiment as lf_run_experiment
        from evaluators.sync_sales_agent_loader import (
            build_prompt_for_agent, 
            get_sales_agent_by_org as get_agents_by_org
        )
        from evaluators.transcript_generator import (
            create_experiment_task,
            create_experiment_task_single_shot,
            TranscriptConfig,
        )
        
        # Find the sales agent to get its name and org
        agents = get_agents_by_org(request.organization_id)
        agent_info = next(
            (a for a in agents if str(a.get("id", "")) == request.sales_agent_id),
            None
        )
        if not agent_info:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Sales agent '{request.sales_agent_id}' not found"
            )
        
        if str(agent_info.get("organization_id", "")) != request.organization_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Sales agent '{request.sales_agent_id}' not found for organization"
            )

        from evaluators.langfuse_evaluator_service import get_dataset as lf_get_dataset
        lf_dataset = lf_get_dataset(request.dataset_name)
        dataset_org = _extract_org_id_from_metadata(getattr(lf_dataset, "metadata", {})) if lf_dataset else None
        if not lf_dataset or dataset_org != request.organization_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset '{request.dataset_name}' not found for organization"
            )

        agent_name = agent_info.get("agent_name", "Agent")
        company_name = agent_info.get("company_name", "Company")
        organization_id = request.organization_id
        user_id = _resolve_actor_user_id(
            request_user_id=request.user_id,
            current_user=current_user,
        )
        
        # Load org-specific prompt from Langfuse (same approach as prompt optimizer)
        from prompt_optimizer.services.prompt_service import PromptService
        ps = PromptService()
        org_prompt_name = ps.find_org_prompt_name(organization_id)
        prompt_text = None
        prompt_obj = None
        
        if org_prompt_name:
            prompt_text, prompt_obj = ps.get_prompt_from_langfuse(org_prompt_name, label="production")
            if prompt_text:
                logger.info(f"Loaded org-specific prompt '{org_prompt_name}' for experiment")
        
        if not prompt_text:
            # Fallback: build via sales agent loader (legacy path)
            logger.info(f"No org-specific prompt found, falling back to agent prompt builder")
            prompt_text, prompt_obj = build_prompt_for_agent(
                request.sales_agent_id, 
                use_langfuse=True
            )
        
        if not prompt_text:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to build prompt for sales agent"
            )
        
        # === DB Persistence: Create or find eval_dataset and eval_run ===
        dataset_db_id = None
        if request.persist_to_db and organization_id:
            try:
                # Find or create eval_dataset for this LangFuse dataset
                result = await session.execute(
                    select(EvalDataset).where(
                        EvalDataset.organization_id == organization_id,
                        EvalDataset.name == request.dataset_name
                    )
                )
                existing_dataset = result.scalar_one_or_none()
                
                if existing_dataset:
                    if not existing_dataset.langfuse_dataset_id and getattr(lf_dataset, "id", None):
                        existing_dataset.langfuse_dataset_id = str(getattr(lf_dataset, "id"))
                        await session.flush()
                    dataset_db_id = str(existing_dataset.id)
                    logger.info(f"Using existing eval_dataset: {dataset_db_id}")
                else:
                    # Create a new dataset record linked to LangFuse dataset
                    new_dataset = EvalDataset(
                        organization_id=organization_id,
                        name=request.dataset_name,
                        description=f"Auto-created from LangFuse dataset: {request.dataset_name}",
                        prompt_name="langfuse-dataset",
                        langfuse_dataset_id=str(getattr(lf_dataset, "id")) if getattr(lf_dataset, "id", None) else None,
                        extra_metadata={
                            "source": "langfuse",
                            "auto_created": True,
                            "sales_agent_id": request.sales_agent_id,
                        }
                    )
                    session.add(new_dataset)
                    await session.flush()
                    dataset_db_id = str(new_dataset.id)
                    logger.info(f"Created new eval_dataset: {dataset_db_id}")
                
                # Create eval_run record
                db_run = EvalRun(
                    organization_id=organization_id,
                    dataset_id=dataset_db_id,
                    prompt_name=request.experiment_name,
                    prompt_version="latest",
                    status="running",
                    config=None,  # Empty per requirements
                    extra_metadata={
                        **(request.metadata or {}),
                        "sales_agent_id": request.sales_agent_id,
                        "agent_name": agent_name,
                        "company_name": company_name,
                        "dataset_name": request.dataset_name,
                    },
                    started_at=datetime.now(timezone.utc),
                    created_by_user_id=user_id,  # Set user_id from request
                )
                session.add(db_run)
                await session.flush()
                db_run_id = str(db_run.id)
                await session.commit()
                logger.info(f"Created eval_run: {db_run_id}")
                
            except Exception as db_err:
                logger.exception("Failed to create DB records for experiment run")
                # Continue without DB persistence
                await session.rollback()
        
        # Create transcript config
        config = TranscriptConfig(max_turns=request.max_turns or 18)

        # Fetch real asset catalogs so transcript tool calls use valid IDs
        asset_catalog_text = ""
        try:
            catalog_parts: list[str] = []

            # Video segment catalog
            from voice_pipeline.services.search.local_video_search_service import LocalVideoSearchService
            video_svc = LocalVideoSearchService()
            segment_catalog = await video_svc.get_segment_catalog_for_organization(organization_id)
            if segment_catalog:
                catalog_parts.append(video_svc.format_segment_catalog_for_prompt(segment_catalog))

            # Presentation slide catalog across every active deck. Each deck's
            # slides are truncated to MAX_SLIDES_PER_DECK so evals mirror the
            # runtime prompt contract.
            from db.repositories.presentation_repository import PresentationRepository
            from voice_pipeline.core.models import (
                MAX_SLIDES_PER_DECK,
                truncate_deck_slides,
            )
            from voice_pipeline.prompts import resolve_deck_display_titles
            pres_repo = PresentationRepository(session)
            eval_decks = await pres_repo.get_active_decks_for_organization(
                UUID(organization_id), include_slides=True
            )
            if eval_decks:
                # Mirror the runtime prompt's duplicate-title disambiguation so
                # evals show the same deck headers the agent was trained on.
                eval_deck_display_titles = resolve_deck_display_titles(eval_decks)
                slide_lines: list[str] = ["# Presentation Slides", ""]
                total_included = 0
                for deck, display_title in zip(eval_decks, eval_deck_display_titles):
                    deck_slides = truncate_deck_slides(
                        list(deck.slides or []), MAX_SLIDES_PER_DECK
                    )
                    if not deck_slides:
                        continue
                    slide_lines.append(f"## Deck: \"{display_title}\"")
                    for s in deck_slides:
                        topics = f" ({', '.join(s.topics)})" if s.topics else ""
                        slide_lines.append(
                            f"- Slide {s.slide_number}: {s.title}{topics}"
                        )
                    slide_lines.append("")
                    total_included += len(deck_slides)
                if total_included > 0:
                    slide_lines.append(
                        f"Total: {total_included} slide(s) across "
                        f"{len(eval_decks)} active deck(s)"
                    )
                    catalog_parts.append("\n".join(slide_lines))

            # Documentation page catalog
            from db.repositories.documentation_page_repository import DocumentationPageRepository
            doc_repo = DocumentationPageRepository(session)
            doc_pages = await doc_repo.get_by_organization_id(UUID(organization_id))
            if doc_pages:
                doc_lines = ["# Documentation Pages", ""]
                for p in doc_pages:
                    category = f" [{p.category}]" if p.category else ""
                    doc_lines.append(f"- {p.title}{category} `{p.path}`")
                doc_lines.append(f"\nTotal: {len(doc_pages)} pages")
                catalog_parts.append("\n".join(doc_lines))

            if catalog_parts:
                asset_catalog_text = "\n\n".join(catalog_parts)
                logger.info("Built asset catalog for eval: %d chars", len(asset_catalog_text))

        except Exception as cat_err:
            logger.warning("Failed to fetch asset catalogs for eval, continuing without: %s", cat_err)

        # Create the task function for transcript generation
        if request.use_single_shot:
            task_func = create_experiment_task_single_shot(
                prompt_text,
                config,
                agent_name=agent_name,
                company_name=company_name,
                asset_catalog_text=asset_catalog_text,
            )
        else:
            task_func = create_experiment_task(
                prompt_text,
                config,
                agent_name=agent_name,
                company_name=company_name,
                asset_catalog_text=asset_catalog_text,
            )
        
        # Run the experiment
        result = lf_run_experiment(
            dataset_name=request.dataset_name,
            experiment_name=request.experiment_name,
            task_func=task_func,
            evaluators=[],
            max_concurrency=request.max_concurrency or 8,
            metadata={
                **(request.metadata or {}),
                "org_id": organization_id,
                "agent_id": request.sales_agent_id,
                "run_id": db_run_id,
            },
        )
        
        if not result:
            # Update run status to failed
            if db_run_id:
                try:
                    db_run_result = await session.execute(
                        select(EvalRun).where(EvalRun.id == db_run_id)
                    )
                    db_run = db_run_result.scalar_one_or_none()
                    if db_run:
                        db_run.status = "failed"
                        db_run.completed_at = datetime.now(timezone.utc)
                        await session.commit()
                except Exception:
                    logger.exception("Failed to mark eval run %s as failed after experiment error", db_run_id)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Experiment execution failed"
            )
        
        # Extract results
        item_results = []
        for item in result.get("item_results", []):
            scores = {}
            for score in item.get("scores", []):
                scores[score.get("name", "unknown")] = {
                    "score": score.get("value"),
                    "reasoning": score.get("comment", ""),
                }
            item_results.append(ExperimentItemResult(
                trace_id=item.get("trace_id"),
                input=item.get("input", {}),
                output=item.get("output"),
                scores=scores,
            ))
        
        # === DB Persistence: Update eval_run and create eval_run_items ===
        if db_run_id:
            try:
                # Update run status
                db_run_result = await session.execute(
                    select(EvalRun).where(EvalRun.id == db_run_id)
                )
                db_run = db_run_result.scalar_one_or_none()
                if db_run:
                    db_run.status = "completed"
                    db_run.completed_at = datetime.now(timezone.utc)
                    # Store actual dataset run UUID from LangFuse (not run_name string)
                    db_run.langfuse_run_id = result.get("dataset_run_id") or result.get("run_name", "")
                    # Metrics will be auto-calculated by DB trigger when scores are added
                    # Don't store trace_ids here - that's not metrics data
                    db_run.metrics = None
                
                # Create eval_run_items for each trace.
                # Resolve FK dataset_item_id from local eval_dataset_items via langfuse_item_id.
                # If missing locally, create a placeholder local dataset item first.
                for idx, item in enumerate(result.get("item_results", [])):
                    # Include langfuse_item_id in input_vars for reference
                    item_input = item.get("input", {})
                    langfuse_item_id = item.get("dataset_item_id")
                    if langfuse_item_id and isinstance(item_input, dict):
                        item_input = {**item_input, "_langfuse_item_id": str(langfuse_item_id)}

                    local_dataset_item_id = None
                    if dataset_db_id and langfuse_item_id:
                        # Attempt to find an existing local mirror for this Langfuse dataset item.
                        local_item_result = await session.execute(
                            select(EvalDatasetItem).where(
                                EvalDatasetItem.dataset_id == dataset_db_id,
                                EvalDatasetItem.langfuse_item_id == str(langfuse_item_id),
                            )
                        )
                        local_item = local_item_result.scalar_one_or_none()

                        if local_item is None:
                            # Backfill a local mirror item so run_items can maintain FK integrity.
                            local_item = await _upsert_local_eval_dataset_item(
                                session=session,
                                dataset_id=dataset_db_id,
                                input_vars=item_input if isinstance(item_input, dict) else {"raw_input": item_input},
                                expected_output=None,
                                metadata={"source": "langfuse-experiment", "auto_created": True},
                                langfuse_item_id=str(langfuse_item_id),
                                order_index=idx,
                                actor_user_id=user_id,
                            )
                        local_dataset_item_id = local_item.id
                    
                    run_item = EvalRunItem(
                        run_id=db_run_id,
                        dataset_item_id=local_dataset_item_id,
                        input_vars=item_input,  # Full persona/goal/constraints JSON + langfuse_item_id
                        output=item.get("output"),
                        trace_id=item.get("trace_id"),
                        langfuse_trace_id=str(langfuse_item_id) if langfuse_item_id else None,  # Store LangFuse item ID here
                        status="completed",
                        started_at=datetime.now(timezone.utc),
                        completed_at=datetime.now(timezone.utc),
                    )
                    session.add(run_item)
                
                await session.commit()
                logger.info(f"Updated eval_run {db_run_id} with {len(item_results)} items")
                
            except Exception as db_err:
                logger.exception("Failed to persist experiment run items for run %s", db_run_id)
                await session.rollback()
        
        return ExperimentResultsResponse(
            success=True,
            run_name=result.get("run_name", ""),
            dataset_name=result.get("dataset_name", ""),
            experiment_name=result.get("experiment_name", ""),
            db_run_id=db_run_id,  # Include DB run ID for score persistence
            trace_ids=result.get("trace_ids", []),
            item_results=item_results,
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to execute experiment for org %s", request.organization_id)
        # Update run status to failed if we have a db_run_id
        if db_run_id:
            try:
                from datetime import datetime, timezone
                db_run_result = await session.execute(
                    select(EvalRun).where(EvalRun.id == db_run_id)
                )
                db_run = db_run_result.scalar_one_or_none()
                if db_run:
                    db_run.status = "failed"
                    db_run.extra_metadata = {**(db_run.extra_metadata or {}), "error": str(e)}
                    db_run.completed_at = datetime.now(timezone.utc)
                    await session.commit()
            except Exception:
                logger.exception("Failed to mark eval run %s as failed after exception", db_run_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to run experiment: {str(e)}"
        )


@router.post("/experiments/scores", response_model=ExperimentScoresResponse)
async def fetch_experiment_scores(
    request: ExperimentScoresRequest,
    session: AsyncSession = Depends(get_session),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    Score a completed experiment with custom evaluators.

    Langfuse-hosted/default evaluator scores are not polled or imported.
    The active published custom evaluator version for the organization is used
    when the run was not created with an explicit custom evaluator version.
    
    Args:
        request: Details of the experiment to score (dataset_name, run_name,
                 and db_run_id)
    """
    from sqlalchemy import select
    from db.models.eval_dataset import EvalDataset, EvalRun, EvalRunItem
    
    try:
        ensure_user_org_access(current_user, str(request.organization_id))
        from .batch_eval_service import _resolve_custom_eval_version_id
        from .custom_eval_service import CustomEvalService
        
        if not request.db_run_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="db_run_id is required for custom experiment scoring"
            )

        run_result = await session.execute(
            select(EvalRun).where(
                EvalRun.id == request.db_run_id,
                EvalRun.organization_id == request.organization_id,
            )
        )
        eval_run = run_result.scalar_one_or_none()
        if not eval_run:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Run not found for organization"
            )

        dataset_result = await session.execute(
            select(EvalDataset).where(EvalDataset.id == eval_run.dataset_id)
        )
        eval_dataset = dataset_result.scalar_one_or_none()
        if not eval_dataset or eval_dataset.name != request.dataset_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Dataset mismatch for organization-scoped run"
            )

        custom_eval_service = CustomEvalService(session)
        if not eval_run.custom_eval_set_version_id:
            eval_run.custom_eval_set_version_id = await _resolve_custom_eval_version_id(
                custom_eval_service=custom_eval_service,
                organization_id=request.organization_id,
                explicit_version_id=None,
                run_custom_evaluators=True,
            )
            await session.flush()

        if eval_run.custom_eval_set_version_id:
            await custom_eval_service.score_run_with_custom_evaluators(
                run=eval_run,
                organization_id=request.organization_id,
            )
        else:
            logger.info(
                "No active custom evaluator version for org %s; experiment %s has no scores",
                request.organization_id,
                request.db_run_id,
            )

        run_items_result = await session.execute(
            select(EvalRunItem).where(EvalRunItem.run_id == request.db_run_id)
        )
        run_items = list(run_items_result.scalars().all())
        formatted_items = [
            {
                "trace_id": item.trace_id,
                "input": item.input_vars or {},
                "output": item.output,
                "scores": item.scores or {},
            }
            for item in run_items
        ]
        all_scored = bool(run_items) and all(bool(item.scores) for item in run_items)

        await session.commit()
        
        return ExperimentScoresResponse(
            items=formatted_items,
            all_scored=all_scored,
            total=len(formatted_items),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to fetch experiment scores for org %s", request.organization_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch scores: {str(e)}"
        )


# ============================================================================
# Trace Score Endpoints
# ============================================================================

@router.get("/traces/{trace_id}/scores", response_model=TraceScoresResponse)
async def get_trace_scores(
    trace_id: str,
    organization_id: str = Query(..., min_length=1, description="Organization ID"),
    session: AsyncSession = Depends(get_session),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    Get scores for a specific LangFuse trace.
    
    Returns all scores attached to the trace, including both
    inline evaluator scores and async evaluator scores.
    
    Args:
        trace_id: The LangFuse trace ID
    """
    try:
        ensure_user_org_access(current_user, organization_id)
        from sqlalchemy import select
        from evaluators.langfuse_evaluator_service import get_trace_scores as lf_get_trace_scores

        from db.models.eval_dataset import EvalRun, EvalRunItem
        trace_result = await session.execute(
            select(EvalRunItem.id)
            .join(EvalRun, EvalRun.id == EvalRunItem.run_id)
            .where(
                EvalRunItem.trace_id == trace_id,
                EvalRun.organization_id == organization_id,
            )
        )
        if not trace_result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Trace not found for organization"
            )

        scores = lf_get_trace_scores(trace_id)
        
        return TraceScoresResponse(
            trace_id=trace_id,
            scores=[TraceScoreDetail(
                name=s.get("name", ""),
                value=s.get("value"),
                comment=s.get("comment"),
                source=s.get("source"),
                created_at=s.get("created_at"),
            ) for s in scores],
            total=len(scores),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to fetch trace scores for trace %s", trace_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch trace scores: {str(e)}"
        )


@router.post("/traces/scores/trigger", response_model=TraceScoreTriggerResponse)
async def trigger_trace_scores(
    request: TraceScoreTriggerRequest,
    session: AsyncSession = Depends(get_session),
    current_user: UserResponse = Depends(_get_eval_user),
):
    """
    Trigger evaluator scoring for existing Langfuse traces.

    This endpoint enqueues configured score jobs for each trace using
    Langfuse score config IDs, optionally waits for scores, and can persist
    fetched scores into matching eval_run_items rows.
    """
    from datetime import datetime, timezone
    from db.models.eval_dataset import EvalRun, EvalRunItem
    from evaluators.langfuse_evaluator_service import (
        enqueue_trace_score_configs,
        get_trace,
        get_trace_scores as lf_get_trace_scores,
    )

    try:
        if current_user is not None:
            ensure_user_org_access(current_user, request.organization_id)

        unique_trace_ids = list(dict.fromkeys([tid for tid in request.trace_ids if tid]))
        if not unique_trace_ids:
            raise HTTPException(status_code=400, detail="No valid trace IDs provided")

        trace_state: list[dict] = []
        queued_total = 0

        for trace_id in unique_trace_ids:
            state: dict = {
                "trace_id": trace_id,
                "queued": False,
                "queue_count": 0,
                "score_count": 0,
                "scores_raw": [],
                "status": "pending",
                "error": None,
            }

            trace_obj = get_trace(trace_id)
            if not trace_obj:
                state["status"] = "failed"
                state["error"] = "Trace not found in Langfuse"
                trace_state.append(state)
                continue

            metadata = getattr(trace_obj, "metadata", None) or {}
            trace_org = _extract_org_id_from_metadata(metadata)

            if trace_org != request.organization_id:
                # Fallback: allow traces that belong to org via local eval run ownership.
                org_trace_result = await session.execute(
                    select(EvalRunItem.id)
                    .join(EvalRun, EvalRun.id == EvalRunItem.run_id)
                    .where(
                        EvalRunItem.trace_id == trace_id,
                        EvalRun.organization_id == request.organization_id,
                    )
                )
                if not org_trace_result.scalar_one_or_none():
                    state["status"] = "failed"
                    state["error"] = "Trace not found for organization"
                    trace_state.append(state)
                    continue

            queue_count = enqueue_trace_score_configs(
                trace_id=trace_id,
                score_config_ids=request.score_config_ids,
            )
            state["queue_count"] = queue_count
            state["queued"] = queue_count > 0
            state["status"] = "queued" if queue_count > 0 else "pending"
            queued_total += queue_count
            trace_state.append(state)

        if request.wait_for_scores:
            deadline = time.time() + request.max_wait_seconds
            while time.time() < deadline:
                waiting = 0
                for state in trace_state:
                    if state["status"] == "failed":
                        continue

                    scores = lf_get_trace_scores(state["trace_id"])
                    state["scores_raw"] = scores
                    state["score_count"] = len(scores)

                    if len(scores) >= request.min_evaluators_per_trace:
                        state["status"] = "completed"
                    else:
                        state["status"] = "waiting"
                        waiting += 1

                if waiting == 0:
                    break
                time.sleep(request.poll_interval)

            for state in trace_state:
                if state["status"] == "waiting":
                    state["status"] = "timed_out"

        if request.persist_to_run_items:
            for state in trace_state:
                if not state["scores_raw"]:
                    continue
                trace_id = state["trace_id"]
                scores_dict = LangfuseScoreService.build_scores_dict(state["scores_raw"])

                run_items_result = await session.execute(
                    select(EvalRunItem)
                    .join(EvalRun, EvalRun.id == EvalRunItem.run_id)
                    .where(
                        EvalRunItem.trace_id == trace_id,
                        EvalRun.organization_id == request.organization_id,
                    )
                )
                run_items = run_items_result.scalars().all()
                for run_item in run_items:
                    run_item.scores = LangfuseScoreService.merge_scores(
                        run_item.scores,
                        scores_dict,
                    )
                    run_item.updated_at = datetime.now(timezone.utc)

            await session.commit()

        traces = [
            TraceScoreTriggerTraceResult(
                trace_id=state["trace_id"],
                queued=state["queued"],
                queue_count=state["queue_count"],
                score_count=state["score_count"],
                scores=[
                    TraceScoreDetail(
                        name=s.get("name", ""),
                        value=s.get("value"),
                        comment=s.get("comment"),
                        source=s.get("source"),
                        created_at=s.get("created_at"),
                    )
                    for s in state["scores_raw"]
                ],
                status=state["status"],
                error=state["error"],
            )
            for state in trace_state
        ]

        completed = sum(1 for t in traces if t.status == "completed")
        all_scored = all(
            (t.status == "completed")
            for t in traces
            if t.status not in ("failed",)
        ) if traces else False

        return TraceScoreTriggerResponse(
            organization_id=request.organization_id,
            requested=len(unique_trace_ids),
            queued=queued_total,
            completed=completed,
            all_scored=all_scored,
            traces=traces,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to trigger trace scoring for org %s", request.organization_id)
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to trigger trace scoring: {str(e)}",
        )


# ============================================================================
# Run Item Update Endpoints
# ============================================================================

@router.patch("/runs/{run_id}/items/{item_id}", response_model=EvalRunItemResponse)
async def update_run_item(
    run_id: str,
    item_id: str,
    request: EvalRunItemUpdateRequest,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    """
    Update a specific run item with scores or other data.
    
    Used to persist evaluation scores after an experiment run.
    Scores should be in the nested format: {"evaluator_name": {"score": 0.85, "reasoning": "..."}}
    
    Args:
        run_id: The eval run ID
        item_id: The eval run item ID
        request: Fields to update (scores, output, trace_id, etc.)
    """
    service = EvalService(session)
    try:
        
        # Build update dict from request
        update_data = {}
        if request.scores is not None:
            update_data["scores"] = request.scores
        if request.output is not None:
            update_data["output"] = request.output
        if request.trace_id is not None:
            update_data["trace_id"] = request.trace_id
        if request.error is not None:
            update_data["error"] = request.error
        if request.status is not None:
            update_data["status"] = request.status
        
        item = await service.update_run_item(run_id, item_id, update_data, current_user)
        return item
        
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        logger.exception("Failed to update run item %s for run %s", item_id, run_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update run item: {str(e)}"
        )


# ============================================================================
# Tool Call Resolution
# ============================================================================


@router.post("/resolve-tool-call", response_model=ResolveToolCallResponse)
async def resolve_tool_call(
    request: ResolveToolCallRequest,
    current_user: UserResponse = Depends(_get_eval_user),
    session: AsyncSession = Depends(get_session),
):
    """
    Resolve a transcript tool call into displayable asset data.

    Looks up the actual asset (video segment, presentation slide, documentation page)
    referenced in a simulated tool call and returns its content for inline display.
    """
    tool_name = request.tool_name
    args = request.arguments
    org_id = request.organization_id

    try:
        org_uuid = UUID(str(org_id))
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid organization_id format",
        )

    ensure_user_org_access(current_user, org_id)

    try:
        def _segment_payload(segment: dict) -> dict:
            return {
                "segment_id": segment.get("segment_id"),
                "label": segment.get("label") or segment.get("custom_label"),
                "description": segment.get("description") or segment.get("custom_description"),
                "media_url": segment.get("media_url"),
                "start_time": segment.get("start_time"),
                "end_time": segment.get("end_time"),
                "start_time_formatted": segment.get("start_time_formatted"),
                "end_time_formatted": segment.get("end_time_formatted"),
                "tags": segment.get("tags") or segment.get("custom_tags", []),
            }

        if tool_name == "fetch_video_segment":
            segment_ref = args.get("segment_ref")
            segment_id = args.get("segment_id")
            lookup_value = segment_ref or segment_id
            if not lookup_value:
                return ResolveToolCallResponse(tool_name=tool_name, resolved=False)

            from voice_pipeline.services.search.local_video_search_service import LocalVideoSearchService
            svc = LocalVideoSearchService()
            if segment_ref:
                resolved_refs = await svc.resolve_segment_references([str(segment_ref)], org_uuid)
                resolved_segment_id = resolved_refs.get(str(segment_ref))
                if not resolved_segment_id:
                    return ResolveToolCallResponse(tool_name=tool_name, resolved=False)
                segment = await svc.get_segment_by_id(resolved_segment_id, org_uuid)
            else:
                segment = await svc.get_segment_by_id(segment_id, org_uuid)
            if not segment:
                return ResolveToolCallResponse(tool_name=tool_name, resolved=False)

            return ResolveToolCallResponse(
                tool_name=tool_name,
                resolved=True,
                data=_segment_payload(segment),
            )

        elif tool_name == "replay_video":
            import asyncio

            from voice_pipeline.services.search.local_video_search_service import LocalVideoSearchService
            svc = LocalVideoSearchService()

            segment_refs = args.get("segment_refs")
            segment_ids = args.get("segment_ids")
            if not isinstance(segment_refs, list):
                segment_refs = []
            if not isinstance(segment_ids, list):
                segment_ids = []
            if not segment_refs and args.get("segment_ref"):
                segment_refs = [args.get("segment_ref")]
            if not segment_ids and args.get("segment_id"):
                segment_ids = [args.get("segment_id")]

            segments: list[dict] = []
            if segment_refs:
                resolved_refs = await svc.resolve_segment_references(
                    [str(segment_ref) for segment_ref in segment_refs],
                    org_uuid,
                )
                resolved_segment_ids = [
                    resolved_refs[str(segment_ref)]
                    for segment_ref in segment_refs
                    if str(segment_ref) in resolved_refs
                ]
                if not resolved_segment_ids:
                    return ResolveToolCallResponse(tool_name=tool_name, resolved=False)
                results = await asyncio.gather(
                    *[svc.get_segment_by_id(str(segment_id), org_uuid) for segment_id in resolved_segment_ids]
                )
                segments = [_segment_payload(seg) for seg in results if seg]
            elif segment_ids:
                results = await asyncio.gather(
                    *[svc.get_segment_by_id(str(sid), org_uuid) for sid in segment_ids]
                )
                segments = [_segment_payload(seg) for seg in results if seg]
            else:
                query = str(args.get("query", "")).strip()
                if not query:
                    return ResolveToolCallResponse(tool_name=tool_name, resolved=False)

                search_results = await svc.search_organization_videos(
                    organization_id=org_uuid,
                    query=query,
                    limit=5,
                )
                segments = [_segment_payload(seg) for seg in search_results if seg]

            if not segments:
                return ResolveToolCallResponse(tool_name=tool_name, resolved=False)

            return ResolveToolCallResponse(
                tool_name=tool_name,
                resolved=True,
                data={"segments": segments},
            )

        elif tool_name == "show_presentation_slide":
            slide_number = args.get("slide_number")
            if slide_number is None:
                return ResolveToolCallResponse(tool_name=tool_name, resolved=False)

            from db.repositories.presentation_repository import PresentationRepository
            from voice_pipeline.prompts import resolve_deck_display_titles
            repo = PresentationRepository(session)
            active_decks = await repo.get_active_decks_for_organization(
                org_uuid, include_slides=True
            )
            # Flatten across decks and keep a reference to deck titles for
            # disambiguation when the caller passed ``deck_title``. Eval
            # replay is best-effort: if ``deck_title`` is absent we resolve
            # against the first matching slide, matching production fallback.
            # Compare against the runtime-resolved display title (with any
            # ``(2)``/``(3)`` suffix) so ``deck_title`` values produced by the
            # agent route to the same deck the runtime would pick.
            active_deck_display_titles = resolve_deck_display_titles(active_decks)
            requested_deck_title = (args.get("deck_title") or "").strip().casefold()
            candidate_slides: list = []
            for deck, display_title in zip(active_decks, active_deck_display_titles):
                if requested_deck_title and (
                    display_title.strip().casefold() != requested_deck_title
                ):
                    continue
                for slide in deck.slides or []:
                    candidate_slides.append(slide)

            if not candidate_slides:
                return ResolveToolCallResponse(tool_name=tool_name, resolved=False)

            # Try matching by slide number first, then fall back to title/topic
            slide = None
            try:
                num = int(slide_number)
                if num >= 1:
                    slide = next(
                        (s for s in candidate_slides if s.slide_number == num), None
                    )
                else:
                    logger.debug("Ignoring non-positive slide_number '%s' for org %s", slide_number, org_id)
            except (ValueError, TypeError) as parse_err:
                logger.debug(
                    "slide_number '%s' is not numeric for org %s (%s)",
                    slide_number,
                    org_id,
                    parse_err,
                )

            if not slide:
                query = str(slide_number).lower().replace("_", " ")
                slide = next(
                    (
                        s for s in candidate_slides
                        if query in (s.title or "").lower()
                        or any(query in t.lower() for t in (s.topics or []))
                    ),
                    None,
                )
            if not slide:
                return ResolveToolCallResponse(tool_name=tool_name, resolved=False)

            return ResolveToolCallResponse(
                tool_name=tool_name,
                resolved=True,
                data={
                    "slide_number": slide.slide_number,
                    "image_url": slide.image_url,
                    "title": slide.title,
                    "content_summary": slide.content_summary,
                    "topics": slide.topics or [],
                    "use_case": slide.use_case,
                },
            )

        elif tool_name == "show_documentation":
            page_path = args.get("page_path")
            if not page_path:
                return ResolveToolCallResponse(tool_name=tool_name, resolved=False)

            from db.repositories.documentation_page_repository import DocumentationPageRepository
            repo = DocumentationPageRepository(session)
            page = await repo.find_by_path(org_uuid, page_path)
            if not page:
                return ResolveToolCallResponse(tool_name=tool_name, resolved=False)

            return ResolveToolCallResponse(
                tool_name=tool_name,
                resolved=True,
                data={
                    "title": page.title,
                    "path": page.path,
                    "url": page.url,
                    "description": page.description,
                    "category": page.category,
                },
            )

        elif tool_name == "schedule_meeting":
            # No external asset to resolve — pass through the arguments
            return ResolveToolCallResponse(
                tool_name=tool_name,
                resolved=True,
                data={
                    "name": args.get("name"),
                    "email": args.get("email"),
                },
            )

        else:
            return ResolveToolCallResponse(tool_name=tool_name, resolved=False)

    except Exception as e:
        logger.exception("Failed to resolve tool call '%s'", tool_name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to resolve tool call: {str(e)}",
        )
