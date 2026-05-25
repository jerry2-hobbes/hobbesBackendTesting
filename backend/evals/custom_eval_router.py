"""
Custom evaluator set management API.
"""

from __future__ import annotations

import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import ensure_user_org_access, get_auth_service
from auth.schemas import UserResponse
from auth.session_dependency import get_session
from db.models.eval_dataset import CustomEvalSet, CustomEvalSetVersion

from .custom_eval_service import CustomEvalService
from .evaluator_builder_agent import EvaluatorBuilderAgent
from .schemas import (
    CustomEvalSetCreateRequest,
    CustomEvalSetListResponse,
    CustomEvalSetResponse,
    CustomEvalSetVersionCreateRequest,
    CustomEvalSetVersionResponse,
    CustomEvalSetVersionUpdateRequest,
    CustomEvalVersionPublishRequest,
    CustomEvalCriterionResponse,
    EvaluatorBuilderRequest,
    EvaluatorBuilderResponse,
    EvaluatorGenerateAndCreateRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/evals/custom-evaluator-sets", tags=["Custom Evaluators"])
_eval_bearer = HTTPBearer(auto_error=False)


async def _get_eval_user_optional(
    credentials: HTTPAuthorizationCredentials | None = Depends(_eval_bearer),
    auth_service=Depends(get_auth_service),
) -> UserResponse | None:
    if not credentials:
        return None
    token = credentials.credentials
    session_info = await auth_service.validate_session_token(token)
    if not session_info:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await auth_service.get_current_user(token)


def _check_auth(current_user: UserResponse | None):
    if current_user is None and os.getenv("EVALS_ALLOW_UNAUTH", "false").lower() != "true":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")


def _check_org_access(current_user: UserResponse | None, organization_id: str) -> None:
    if current_user is None:
        return
    ensure_user_org_access(current_user, organization_id)


async def _build_version_response(
    service: CustomEvalService,
    version: CustomEvalSetVersion,
) -> CustomEvalSetVersionResponse:
    criteria = await service.get_criteria_for_version(str(version.id))
    criteria_response = [
        CustomEvalCriterionResponse.model_validate(criterion)
        for criterion in criteria
    ]
    data = CustomEvalSetVersionResponse.model_validate(version).model_dump()
    data["criteria"] = [c.model_dump() for c in criteria_response]
    return CustomEvalSetVersionResponse(**data)


async def _build_set_response(
    service: CustomEvalService,
    custom_set: CustomEvalSet,
    include_versions: bool = False,
) -> CustomEvalSetResponse:
    active_version = None
    versions = []
    set_data = CustomEvalSetResponse.model_validate(custom_set).model_dump()

    if custom_set.active_version_id:
        _, active_ver, _ = await service.get_version_for_org(
            version_id=str(custom_set.active_version_id),
            organization_id=str(custom_set.organization_id),
        )
        if active_ver:
            active_version = await _build_version_response(service, active_ver)

    if include_versions:
        all_versions = await service.get_versions_for_set(str(custom_set.id))
        versions = [await _build_version_response(service, version) for version in all_versions]

    set_data["active_version"] = active_version.model_dump() if active_version else None
    set_data["versions"] = [v.model_dump() for v in versions]
    return CustomEvalSetResponse(**set_data)


@router.post("", response_model=CustomEvalSetResponse, status_code=status.HTTP_201_CREATED)
async def create_custom_eval_set(
    request: CustomEvalSetCreateRequest,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    _check_auth(current_user)
    _check_org_access(current_user, request.organization_id)

    service = CustomEvalService(session)
    user_id = request.user_id or (str(current_user.id) if current_user else None)

    try:
        custom_set = await service.create_eval_set(
            organization_id=request.organization_id,
            name=request.name,
            description=request.description,
            user_id=user_id,
        )

        if request.initial_version:
            await service.create_set_version(
                custom_set=custom_set,
                notes=request.initial_version.notes,
                model_name=request.initial_version.model_name,
                temperature=request.initial_version.temperature,
                criteria_payloads=[criterion.model_dump() for criterion in request.initial_version.criteria],
                user_id=user_id,
                copy_from_active=request.initial_version.copy_from_active,
            )

        await session.commit()
        await session.refresh(custom_set)
        return await _build_set_response(service, custom_set, include_versions=True)
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc))
    except IntegrityError as exc:
        await session.rollback()
        logger.warning("Duplicate custom evaluator set name: %s", request.name)
        raise HTTPException(
            status_code=409,
            detail="A custom evaluator set with this name already exists in this organization.",
        )
    except Exception as exc:
        await session.rollback()
        logger.exception("Failed to create custom evaluator set")
        raise HTTPException(status_code=500, detail=f"Failed to create custom evaluator set: {exc}")


@router.get("", response_model=CustomEvalSetListResponse)
async def list_custom_eval_sets(
    organization_id: str = Query(..., min_length=1),
    include_versions: bool = Query(default=False),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    _check_auth(current_user)
    _check_org_access(current_user, organization_id)

    service = CustomEvalService(session)
    sets = await service.list_eval_sets_for_org(organization_id)
    payload = [await _build_set_response(service, item, include_versions=include_versions) for item in sets]
    return CustomEvalSetListResponse(sets=payload, total=len(payload))


# ======================================================================
# Builder Agent endpoints  (must appear BEFORE /{set_id} — fixed paths
# take priority only when registered before parameterised routes)
# ======================================================================


@router.post("/generate-criteria", response_model=EvaluatorBuilderResponse)
async def generate_criteria_preview(
    request: EvaluatorBuilderRequest,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Generate a judge rubric from a plain-English description.

    **Preview-only** - nothing is saved to the database.
    Review / edit the returned rubric, then call ``POST /`` with an
    ``initial_version`` to persist the edited preview. Use
    ``POST /generate-and-create`` only for a one-shot generated draft.
    """
    _check_auth(current_user)
    if request.organization_id:
        _check_org_access(current_user, request.organization_id)

    try:
        from .training_eval_context_service import build_training_context_metadata

        training_context = None
        if request.use_training_context and request.organization_id:
            from .training_eval_context_service import TrainingEvalContextService

            training_context = await TrainingEvalContextService(session).build_context(
                organization_id=request.organization_id,
                interviewer_id=request.interviewer_id,
            )

        agent = EvaluatorBuilderAgent()
        result = await agent.generate(
            description=request.description,
            name_hint=request.name_hint,
            training_context=training_context,
            optimization_goal=request.optimization_goal,
            desired_outcome=request.desired_outcome,
            target_audience=request.target_audience,
        )
        generation_context = build_training_context_metadata(
            training_context=training_context,
            optimization_goal=request.optimization_goal,
            desired_outcome=request.desired_outcome,
            target_audience=request.target_audience,
        )
        return EvaluatorBuilderResponse(
            suggested_name=result.suggested_name,
            suggested_slug=result.suggested_slug,
            suggested_description=result.suggested_description,
            rubric=result.rubric,
            key_checkpoints=result.key_checkpoints,
            diagnostic_tags=result.diagnostic_tags,
            generation_context=generation_context,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("Builder agent failed")
        raise HTTPException(status_code=500, detail=f"Builder agent error: {exc}")


@router.post("/generate-and-create", response_model=CustomEvalSetResponse, status_code=status.HTTP_201_CREATED)
async def generate_and_create_eval_set(
    request: EvaluatorGenerateAndCreateRequest,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Generate rubric(s) via the builder agent AND create a custom eval set
    with a **draft** version.

    - Always generates the primary criterion from ``description`` / ``name``.
    - If ``additional_criteria`` is provided, each entry is generated in parallel
      and included as extra criteria in the same version (max 10 total).

    The version is in ``draft`` status so the user can review / edit
    the rubric before publishing.
    """
    _check_auth(current_user)
    _check_org_access(current_user, request.organization_id)

    try:
        import asyncio as _asyncio
        from .training_eval_context_service import (
            TrainingEvalContextService,
            build_training_context_metadata,
        )

        agent = EvaluatorBuilderAgent()
        training_context = None
        if request.use_training_context:
            training_context = await TrainingEvalContextService(session).build_context(
                organization_id=request.organization_id,
                interviewer_id=request.interviewer_id,
            )
        provenance = build_training_context_metadata(
            training_context=training_context,
            optimization_goal=request.optimization_goal,
            desired_outcome=request.desired_outcome,
            target_audience=request.target_audience,
        )

        # Build generate coroutines: primary first, then additional
        primary_coro = agent.generate(
            description=request.description,
            name_hint=request.name,
            training_context=training_context,
            optimization_goal=request.optimization_goal,
            desired_outcome=request.desired_outcome,
            target_audience=request.target_audience,
        )
        additional_coros = [
            agent.generate(
                description=extra.description,
                name_hint=extra.name_hint,
                training_context=training_context,
                optimization_goal=request.optimization_goal,
                desired_outcome=request.desired_outcome,
                target_audience=request.target_audience,
            )
            for extra in request.additional_criteria
        ]

        # Fan out all LLM calls in parallel
        all_results = await _asyncio.gather(primary_coro, *additional_coros)
        primary_result = all_results[0]
        additional_results = all_results[1:]

        set_name = request.name or primary_result.suggested_name
        user_id = request.user_id or (str(current_user.id) if current_user else None)

        service = CustomEvalService(session)
        custom_set = await service.create_eval_set(
            organization_id=request.organization_id,
            name=set_name,
            description=primary_result.suggested_description,
            user_id=user_id,
        )

        criteria_payload = [
            {
                "key": primary_result.suggested_slug,
                "name": primary_result.suggested_name,
                "rubric": primary_result.rubric,
                "score_type": "integer_0_100",
                "weight": 1.0,
                "order_index": 0,
                "is_required": True,
                "metadata": {
                    "generated_by": "evaluator_builder_agent",
                    "user_description": request.description,
                    "key_checkpoints": primary_result.key_checkpoints,
                    "diagnostic_tags": primary_result.diagnostic_tags,
                    "generation_context": provenance,
                },
            }
        ]

        for idx, (extra_input, extra_result) in enumerate(
            zip(request.additional_criteria, additional_results), start=1
        ):
            criteria_payload.append(
                {
                    "key": extra_result.suggested_slug,
                    "name": extra_result.suggested_name,
                    "rubric": extra_result.rubric,
                    "score_type": "integer_0_100",
                    "weight": 1.0,
                    "order_index": idx,
                    "is_required": True,
                    "metadata": {
                        "generated_by": "evaluator_builder_agent",
                        "user_description": extra_input.description,
                        "key_checkpoints": extra_result.key_checkpoints,
                        "diagnostic_tags": extra_result.diagnostic_tags,
                        "generation_context": provenance,
                    },
                }
            )

        notes_desc = request.description[:150]
        if request.additional_criteria:
            notes_desc += f" (+{len(request.additional_criteria)} more criterion/criteria)"

        notes_prefix = "Auto-generated from training context" if training_context else "Auto-generated from description"
        await service.create_set_version(
            custom_set=custom_set,
            notes=f"{notes_prefix}: {notes_desc}",
            model_name=request.model_name,
            temperature=request.temperature,
            criteria_payloads=criteria_payload,
            user_id=user_id,
        )

        await session.commit()
        await session.refresh(custom_set)
        return await _build_set_response(service, custom_set, include_versions=True)

    except HTTPException:
        raise
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc))
    except IntegrityError:
        await session.rollback()
        logger.warning("Generated custom evaluator set conflict: %s", request.name)
        raise HTTPException(
            status_code=409,
            detail=(
                "A custom evaluator set with this name already exists, or generated "
                "criteria keys conflicted. Please choose a different name or regenerate."
            ),
        )
    except Exception as exc:
        await session.rollback()
        logger.exception("Failed to generate and create custom evaluator set")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to generate and create custom evaluator set: {exc}",
        )


# ======================================================================
# Parameterised routes  (must appear AFTER fixed-path routes above)
# ======================================================================


@router.get("/{set_id}", response_model=CustomEvalSetResponse)
async def get_custom_eval_set(
    set_id: str,
    organization_id: str = Query(..., min_length=1),
    include_versions: bool = Query(default=True),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    _check_auth(current_user)
    _check_org_access(current_user, organization_id)

    service = CustomEvalService(session)
    custom_set = await service.get_eval_set_for_org(set_id=set_id, organization_id=organization_id)
    if not custom_set:
        raise HTTPException(status_code=404, detail="Custom evaluator set not found")
    return await _build_set_response(service, custom_set, include_versions=include_versions)


@router.post("/{set_id}/versions", response_model=CustomEvalSetVersionResponse, status_code=status.HTTP_201_CREATED)
async def create_custom_eval_set_version(
    set_id: str,
    request: CustomEvalSetVersionCreateRequest,
    organization_id: str = Query(..., min_length=1),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    _check_auth(current_user)
    _check_org_access(current_user, organization_id)

    service = CustomEvalService(session)
    user_id = str(current_user.id) if current_user else None
    custom_set = await service.get_eval_set_for_org(set_id=set_id, organization_id=organization_id)
    if not custom_set:
        raise HTTPException(status_code=404, detail="Custom evaluator set not found")

    try:
        version, _ = await service.create_set_version(
            custom_set=custom_set,
            notes=request.notes,
            model_name=request.model_name,
            temperature=request.temperature,
            criteria_payloads=[criterion.model_dump() for criterion in request.criteria],
            user_id=user_id,
            copy_from_active=request.copy_from_active,
            remove_keys=request.remove_keys,
        )
        await session.commit()
        await session.refresh(version)
        return await _build_version_response(service, version)
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        await session.rollback()
        logger.exception("Failed to create custom evaluator version")
        raise HTTPException(status_code=500, detail=f"Failed to create custom evaluator version: {exc}")


@router.put("/{set_id}/versions/{version_id}", response_model=CustomEvalSetVersionResponse)
async def update_custom_eval_set_version(
    set_id: str,
    version_id: str,
    request: CustomEvalSetVersionUpdateRequest,
    organization_id: str = Query(..., min_length=1),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Update a draft version's metadata and criteria (full replacement)."""
    _check_auth(current_user)
    _check_org_access(current_user, organization_id)

    service = CustomEvalService(session)
    user_id = str(current_user.id) if current_user else None

    custom_set, version, _ = await service.get_version_for_org(
        version_id=version_id,
        organization_id=organization_id,
    )
    if not version or not custom_set or str(custom_set.id) != str(set_id):
        raise HTTPException(status_code=404, detail="Custom evaluator version not found")

    try:
        version, _ = await service.update_set_version(
            version=version,
            notes=request.notes,
            model_name=request.model_name,
            temperature=request.temperature,
            criteria_payloads=[c.model_dump() for c in request.criteria],
            user_id=user_id,
        )
        await session.commit()
        await session.refresh(version)
        return await _build_version_response(service, version)
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        await session.rollback()
        logger.exception("Failed to update custom evaluator version")
        raise HTTPException(status_code=500, detail=f"Failed to update custom evaluator version: {exc}")


@router.delete("/{set_id}/versions/{version_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_custom_eval_set_version(
    set_id: str,
    version_id: str,
    organization_id: str = Query(..., min_length=1),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Delete a draft version and its criteria."""
    _check_auth(current_user)
    _check_org_access(current_user, organization_id)

    service = CustomEvalService(session)

    custom_set, version, _ = await service.get_version_for_org(
        version_id=version_id,
        organization_id=organization_id,
    )
    if not version or not custom_set or str(custom_set.id) != str(set_id):
        raise HTTPException(status_code=404, detail="Custom evaluator version not found")

    try:
        await service.delete_set_version(version)
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        await session.rollback()
        logger.exception("Failed to delete custom evaluator version")
        raise HTTPException(status_code=500, detail=f"Failed to delete custom evaluator version: {exc}")


@router.post("/{set_id}/versions/{version_id}/publish", response_model=CustomEvalSetResponse)
async def publish_custom_eval_set_version(
    set_id: str,
    version_id: str,
    request: CustomEvalVersionPublishRequest,
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    _check_auth(current_user)
    _check_org_access(current_user, request.organization_id)

    service = CustomEvalService(session)
    user_id = request.user_id or (str(current_user.id) if current_user else None)

    custom_set = await service.get_eval_set_for_org(set_id=set_id, organization_id=request.organization_id)
    if not custom_set:
        raise HTTPException(status_code=404, detail="Custom evaluator set not found")

    _, version, _ = await service.get_version_for_org(
        version_id=version_id,
        organization_id=request.organization_id,
    )
    if not version or str(version.set_id) != str(custom_set.id):
        raise HTTPException(status_code=404, detail="Custom evaluator version not found")

    try:
        await service.publish_version(custom_set=custom_set, version=version, user_id=user_id)
        await session.commit()
        await session.refresh(custom_set)

        return await _build_set_response(service, custom_set, include_versions=True)
    except Exception as exc:
        await session.rollback()
        logger.exception("Failed to publish custom evaluator version")
        raise HTTPException(status_code=500, detail=f"Failed to publish custom evaluator version: {exc}")


@router.delete("/{set_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_custom_eval_set(
    set_id: str,
    organization_id: str = Query(..., min_length=1),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """Delete an eval set and all its versions/criteria."""
    _check_auth(current_user)
    _check_org_access(current_user, organization_id)

    service = CustomEvalService(session)
    custom_set = await service.get_eval_set_for_org(set_id=set_id, organization_id=organization_id)
    if not custom_set:
        raise HTTPException(status_code=404, detail="Custom evaluator set not found")

    try:
        await service.delete_eval_set(custom_set)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        logger.exception("Failed to delete custom evaluator set")
        raise HTTPException(status_code=500, detail=f"Failed to delete custom evaluator set: {exc}")
