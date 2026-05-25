"""
Step: GenerateDataset

Generates synthetic personas and uploads them as a Langfuse dataset.
Only runs when config includes a ``generate_dataset`` section.
"""

import asyncio
import logging
import time
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evals.workflow_steps.base import (
    StepResult,
    check_cancelled,
    load_batch,
    mark_step_complete,
)

logger = logging.getLogger(__name__)

_INTERVIEWER_CONTEXT_TIMEOUT_SECONDS = 30
_PERSONA_GENERATION_TIMEOUT_SECONDS = 90
_DATASET_CREATE_TIMEOUT_SECONDS = 20
_PERSONA_UPLOAD_TIMEOUT_SECONDS = 20
_PERSONA_UPLOAD_CONCURRENCY = 5


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    batch_id: Optional[str],
    config: dict[str, Any],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> StepResult:
    """Generate a dataset of synthetic personas if configured."""
    if config.get("skip_baseline_scoring"):
        logger.info(
            "GenerateDataset: skipping (skip_baseline_scoring=True) batch=%s org=%s",
            batch_id, organization_id,
        )
        return StepResult(status="continue", batch_id=batch_id, step_data=step_data)

    generate_config = config.get("generate_dataset")
    if not generate_config:
        # Nothing to generate — pass through
        return StepResult(
            status="continue",
            batch_id=batch_id,
            step_data=step_data,
        )

    from evals.services import (
        generate_personas_with_gemini,
        gather_persona_generation_interviewer_context,
    )
    from evaluators.eval_db_service import create_langfuse_dataset, add_persona_input_to_langfuse

    if batch_id:
        await check_cancelled(session, batch_id)
        batch = await load_batch(session, batch_id, organization_id)
        batch.status = "generating_dataset"
        await session.commit()

    step_start = time.monotonic()

    logger.info("Generating dataset for org %s", organization_id)
    ds_name = generate_config["dataset_name"]
    interviewer_context = await asyncio.wait_for(
        gather_persona_generation_interviewer_context(
            session=session,
            organization_id=organization_id,
        ),
        timeout=_INTERVIEWER_CONTEXT_TIMEOUT_SECONDS,
    )
    personas = await asyncio.wait_for(
        asyncio.to_thread(
            generate_personas_with_gemini,
            num_personas=generate_config.get("num_personas", 10),
            dataset_name=ds_name,
            interviewer_context=interviewer_context,
        ),
        timeout=_PERSONA_GENERATION_TIMEOUT_SECONDS,
    )
    if not personas:
        raise RuntimeError(
            f"Dataset generation produced 0 personas for org {organization_id} — "
            f"check Gemini API quota/configuration"
        )

    await asyncio.wait_for(
        asyncio.to_thread(
            create_langfuse_dataset,
            name=ds_name,
            description="Auto-generated for workflow",
            metadata={"organization_id": organization_id, "source": "workflow"},
        ),
        timeout=_DATASET_CREATE_TIMEOUT_SECONDS,
    )

    upload_semaphore = asyncio.Semaphore(_PERSONA_UPLOAD_CONCURRENCY)

    async def _upload_persona(persona: Any) -> None:
        async with upload_semaphore:
            await asyncio.wait_for(
                asyncio.to_thread(
                    add_persona_input_to_langfuse,
                    dataset_name=ds_name,
                    input_data=persona.model_dump(),
                    metadata={"organization_id": organization_id},
                ),
                timeout=_PERSONA_UPLOAD_TIMEOUT_SECONDS,
            )

    await asyncio.gather(*[_upload_persona(p) for p in personas])

    # Prepend generated dataset to the list
    existing_ds = list(step_data.get("dataset_names") or config.get("dataset_names") or [])
    updated_dataset_names = [ds_name] + existing_ds

    elapsed = time.monotonic() - step_start
    logger.info("Generated dataset '%s' with %d personas in %.1fs", ds_name, len(personas), elapsed)

    if batch_id:
        batch = await load_batch(session, batch_id, organization_id)
        await mark_step_complete(session, batch, "generating_dataset")

    return StepResult(
        status="continue",
        batch_id=batch_id,
        step_data={
            **step_data,
            "dataset_names": updated_dataset_names,
            "step_timings": {
                **step_data.get("step_timings", {}),
                "generating_dataset": round(elapsed, 2),
            },
        },
    )
