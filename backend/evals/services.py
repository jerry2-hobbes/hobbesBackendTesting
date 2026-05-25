"""
Services for evaluation datasets and runs.
"""

from typing import Any, Dict, List, Optional
import os
import logging
import json
from datetime import datetime, timezone
from uuid import UUID
import google.genai as genai
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from auth.dependencies import ensure_user_org_access
from auth.schemas import UserResponse
from db.models.eval_dataset import EvalDataset, EvalDatasetItem, EvalRun, EvalRunItem
from db.models.onboarding_interviewer import OnboardingInterviewer
from db.models.onboarding_interviewer_knowledge_profile import OnboardingInterviewerKnowledgeProfile
from db.models.onboarding_interviewer_session import OnboardingInterviewerSession
from db.models.onboarding_interviewer_entry import OnboardingInterviewerEntry
from services.langfuse_service import get_langfuse
from .langfuse_sync import create_dataset, create_dataset_item, create_experiment_or_run, _extract_id
from services.langfuse_service import get_prompt, compile_prompt

logger = logging.getLogger(__name__)

EVAL_PERSONA_MODEL = os.getenv("EVAL_PERSONA_MODEL", "gemini-2.5-pro")

from .schemas import (
    EvalDatasetCreate,
    EvalDatasetItemBulkCreate,
    EvalRunCreate,
    EvalRunUpdateRequest,
    PERSONA_AGE_RANGES,
)


class EvalService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self._gemini_client = None

    def _get_gemini_client(self):
        if self._gemini_client:
            return self._gemini_client
        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY not configured")
        self._gemini_client = genai.Client(api_key=api_key)
        return self._gemini_client

    def _generate_with_gemini(self, prompt_text: str) -> str:
        client = self._get_gemini_client()
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt_text,
        )
        return (response.text or "").strip()

    def _get_score_config_ids(self) -> list[str]:
        raw = (os.getenv("EVAL_LANGFUSE_SCORE_CONFIG_IDS") or "").strip()
        if raw:
            return [v.strip() for v in raw.split(",") if v.strip()]
        return []

    def _score_trace_configs(self, langfuse: Any, trace_id: str) -> None:
        create_score = getattr(langfuse, "create_score", None) or getattr(langfuse, "score", None)
        if not create_score:
            logger.warning("Langfuse SDK does not support create_score")
            return
        score_config_ids = self._get_score_config_ids()
        if not score_config_ids:
            logger.info("Skipping score enqueue because EVAL_LANGFUSE_SCORE_CONFIG_IDS is not configured")
            return
        for config_id in score_config_ids:
            try:
                create_score(
                    trace_id=trace_id,
                    name="eval",
                    value=0,
                    data_type="NUMERIC",
                    comment="Queued evaluator run",
                    config_id=config_id,
                    score_id=f"{trace_id}:{config_id}",
                )
            except Exception as e:
                logger.warning("Failed to create score for trace %s config %s: %s", trace_id, config_id, e)

    def _ensure_access(self, user: Optional[UserResponse], organization_id: str) -> None:
        if user is None:
            if os.getenv("EVALS_ALLOW_UNAUTH", "false").lower() == "true":
                return
            raise ValueError("Unauthorized")
        ensure_user_org_access(user, organization_id)

    async def create_dataset(self, request: EvalDatasetCreate, user: Optional[UserResponse]) -> EvalDataset:
        self._ensure_access(user, str(request.organization_id))
        dataset = EvalDataset(
            organization_id=str(request.organization_id),
            name=request.name,
            description=request.description,
            prompt_name=request.prompt_name,
            input_schema=request.input_schema,
            output_schema=request.output_schema,
            extra_metadata=request.metadata,
            created_by_user_id=str(user.id) if user else None,
            updated_by_user_id=str(user.id) if user else None,
        )
        self.session.add(dataset)
        await self.session.commit()
        await self.session.refresh(dataset)
        return dataset

    async def list_datasets(self, organization_id: str, user: Optional[UserResponse]) -> List[EvalDataset]:
        self._ensure_access(user, organization_id)
        result = await self.session.execute(
            select(EvalDataset)
            .where(EvalDataset.organization_id == organization_id)
            .order_by(EvalDataset.created_at.desc())
        )
        return result.scalars().all()

    async def get_dataset(self, dataset_id: str, user: Optional[UserResponse]) -> Optional[EvalDataset]:
        result = await self.session.execute(
            select(EvalDataset).where(EvalDataset.id == dataset_id)
        )
        dataset = result.scalar_one_or_none()
        if dataset:
            self._ensure_access(user, dataset.organization_id)
        return dataset

    async def create_dataset_items(
        self,
        dataset_id: str,
        request: EvalDatasetItemBulkCreate,
        user: Optional[UserResponse],
    ) -> List[EvalDatasetItem]:
        dataset = await self.get_dataset(dataset_id, user)
        if not dataset:
            raise ValueError("Dataset not found")

        items: List[EvalDatasetItem] = []
        for item in request.items:
            items.append(
                EvalDatasetItem(
                    dataset_id=dataset_id,
                    input_vars=item.input_vars,
                    expected_output=item.expected_output,
                    extra_metadata=item.metadata,
                    order_index=item.order_index,
                    created_by_user_id=str(user.id) if user else None,
                    updated_by_user_id=str(user.id) if user else None,
                )
            )

        self.session.add_all(items)
        await self.session.commit()
        for item in items:
            await self.session.refresh(item)
        return items

    async def list_dataset_items(self, dataset_id: str, user: Optional[UserResponse]) -> List[EvalDatasetItem]:
        dataset = await self.get_dataset(dataset_id, user)
        if not dataset:
            raise ValueError("Dataset not found")
        result = await self.session.execute(
            select(EvalDatasetItem)
            .where(EvalDatasetItem.dataset_id == dataset_id)
            .order_by(EvalDatasetItem.order_index.asc().nullslast(), EvalDatasetItem.created_at.asc())
        )
        return result.scalars().all()

    async def create_run(self, request: EvalRunCreate, user: Optional[UserResponse]) -> EvalRun:
        self._ensure_access(user, str(request.organization_id))
        dataset = await self.get_dataset(str(request.dataset_id), user)
        if not dataset:
            raise ValueError("Dataset not found")

        run = EvalRun(
            organization_id=str(request.organization_id),
            dataset_id=str(request.dataset_id),
            custom_eval_set_version_id=(
                str(request.custom_eval_set_version_id)
                if request.custom_eval_set_version_id
                else None
            ),
            prompt_name=request.prompt_name,
            prompt_version=request.prompt_version,
            status="queued",
            config=request.config,
            metrics=None,
            extra_metadata=request.metadata,
            created_by_user_id=str(user.id) if user else None,
        )
        self.session.add(run)
        await self.session.flush()

        result = await self.session.execute(
            select(EvalDatasetItem).where(EvalDatasetItem.dataset_id == str(request.dataset_id))
        )
        dataset_items = result.scalars().all()

        run_items = [
            EvalRunItem(
                run_id=run.id,
                dataset_item_id=item.id,
                input_vars=item.input_vars,
                status="queued",
            )
            for item in dataset_items
        ]
        if run_items:
            self.session.add_all(run_items)

        await self.session.commit()
        await self.session.refresh(run)
        return run

    async def list_runs(self, organization_id: str, user: Optional[UserResponse]) -> List[EvalRun]:
        self._ensure_access(user, organization_id)
        result = await self.session.execute(
            select(EvalRun)
            .where(EvalRun.organization_id == organization_id)
            .order_by(EvalRun.created_at.desc())
        )
        return result.scalars().all()

    async def get_run(self, run_id: str, user: Optional[UserResponse]) -> Optional[EvalRun]:
        result = await self.session.execute(
            select(EvalRun).where(EvalRun.id == run_id)
        )
        run = result.scalar_one_or_none()
        if run:
            self._ensure_access(user, run.organization_id)
        return run

    async def update_run(
        self, run_id: str, request: EvalRunUpdateRequest, user: Optional[UserResponse]
    ) -> EvalRun:
        """Update an existing eval run."""
        run = await self.get_run(run_id, user)
        if not run:
            raise ValueError("Run not found")
        
        if request.status is not None:
            run.status = request.status
        if request.langfuse_run_id is not None:
            run.langfuse_run_id = request.langfuse_run_id
        if request.metrics is not None:
            logger.warning(
                "Ignoring manual metrics update for eval run %s; metrics are system-managed",
                run_id,
            )
        if request.completed_at is not None:
            run.completed_at = request.completed_at
        
        run.updated_at = datetime.now(timezone.utc)
        
        await self.session.commit()
        await self.session.refresh(run)
        return run

    async def list_run_items(self, run_id: str, user: Optional[UserResponse]) -> List[EvalRunItem]:
        run = await self.get_run(run_id, user)
        if not run:
            raise ValueError("Run not found")
        result = await self.session.execute(
            select(EvalRunItem)
            .where(EvalRunItem.run_id == run_id)
            .order_by(EvalRunItem.created_at.asc())
        )
        return result.scalars().all()

    async def update_run_item(
        self, run_id: str, item_id: str, update_data: Dict[str, Any], user: Optional[UserResponse]
    ) -> EvalRunItem:
        """
        Update a specific run item with new data (scores, output, etc.).
        
        Args:
            run_id: The run ID
            item_id: The run item ID
            update_data: Fields to update (scores, output, trace_id, error, status)
            user: Current user for access control
            
        Returns:
            Updated EvalRunItem
        """
        run = await self.get_run(run_id, user)
        if not run:
            raise ValueError("Run not found")
        
        result = await self.session.execute(
            select(EvalRunItem).where(
                EvalRunItem.id == item_id,
                EvalRunItem.run_id == run_id
            )
        )
        item = result.scalar()
        
        if not item:
            raise ValueError("Run item not found")
        
        # Update allowed fields
        if "scores" in update_data:
            item.scores = update_data["scores"]
        if "output" in update_data:
            item.output = update_data["output"]
        if "trace_id" in update_data:
            item.trace_id = update_data["trace_id"]
        if "error" in update_data:
            item.error_message = update_data["error"]
        if "status" in update_data:
            item.status = update_data["status"]
        
        item.updated_at = datetime.now(timezone.utc)
        
        await self.session.commit()
        await self.session.refresh(item)
        return item

    async def sync_dataset_to_langfuse(self, dataset_id: str, user: Optional[UserResponse]) -> Dict[str, Any]:
        try:
            dataset = await self.get_dataset(dataset_id, user)
            if not dataset:
                raise ValueError("Dataset not found")

            langfuse = get_langfuse()
            if not langfuse:
                raise ValueError("Langfuse is not configured")

            if not dataset.langfuse_dataset_id:
                created = create_dataset(
                    langfuse=langfuse,
                    name=dataset.name,
                    description=dataset.description,
                    metadata={
                        "organization_id": dataset.organization_id,
                        "prompt_name": dataset.prompt_name,
                    },
                )
                dataset.langfuse_dataset_id = _extract_id(created)
                if not dataset.langfuse_dataset_id:
                    raise ValueError("Failed to create Langfuse dataset")
                await self.session.commit()

            items = await self.list_dataset_items(dataset_id, user)
            created_count = 0
            for item in items:
                if item.langfuse_item_id:
                    continue
                metadata = dict(item.extra_metadata or {})
                metadata["eval_dataset_item_id"] = str(item.id)
                created_item = create_dataset_item(
                    langfuse=langfuse,
                    dataset_name=dataset.name,
                    input_vars=item.input_vars,
                    expected_output=item.expected_output,
                    metadata=metadata,
                )
                item.langfuse_item_id = _extract_id(created_item)
                if not item.langfuse_item_id:
                    raise ValueError("Failed to create Langfuse dataset item")
                created_count += 1

            await self.session.commit()
            await self.session.refresh(dataset)

            return {
                "dataset": dataset,
                "created_items": created_count,
                "total_items": len(items),
            }
        except Exception as e:
            logger.exception("Failed to sync eval dataset to Langfuse: %s", e)
            raise

    async def sync_run_to_langfuse(self, run_id: str, user: Optional[UserResponse]) -> EvalRun:
        try:
            run = await self.get_run(run_id, user)
            if not run:
                raise ValueError("Run not found")

            langfuse = get_langfuse()
            if not langfuse:
                raise ValueError("Langfuse is not configured")

            dataset = await self.get_dataset(run.dataset_id, user)
            if not dataset:
                raise ValueError("Dataset not found")

            if not dataset.langfuse_dataset_id:
                await self.sync_dataset_to_langfuse(run.dataset_id, user)
                await self.session.refresh(dataset)

            if not run.langfuse_run_id:
                created = create_experiment_or_run(
                    langfuse=langfuse,
                    name=f"{run.prompt_name}::{run.id}",
                    dataset_id=dataset.langfuse_dataset_id,
                    metadata={
                        "organization_id": run.organization_id,
                        "dataset_id": run.dataset_id,
                        "prompt_name": run.prompt_name,
                        "prompt_version": run.prompt_version,
                    },
                    prompt_name=run.prompt_name,
                    prompt_version=run.prompt_version,
                )
                run.langfuse_run_id = _extract_id(created)
                if run.langfuse_run_id:
                    await self.session.commit()
                    await self.session.refresh(run)
                else:
                    logger.warning("Langfuse SDK does not support run/experiment creation; skipping.")

            return run
        except Exception as e:
            logger.exception("Failed to sync eval run to Langfuse: %s", e)
            raise

    async def execute_run(self, run_id: str, user: Optional[UserResponse]) -> EvalRun:
        run = await self.get_run(run_id, user)
        if not run:
            raise ValueError("Run not found")

        dataset = await self.get_dataset(run.dataset_id, user)
        if not dataset:
            raise ValueError("Dataset not found")

        run.status = "running"
        run.started_at = datetime.now(timezone.utc)
        await self.session.commit()

        # Best-effort: trigger Langfuse experiment runner if available
        try:
            langfuse = get_langfuse()
            if langfuse and dataset.langfuse_dataset_id:
                self._run_langfuse_experiment(langfuse, dataset, run)
        except Exception as e:
            logger.warning("Langfuse experiment runner failed: %s", e)

        # Local execution to populate run items (compile prompt only)
        prompt = None
        prompt_name = run.prompt_name or dataset.prompt_name
        try:
            prompt = get_prompt(prompt_name, label="latest")
        except Exception:
            logger.exception("Failed to fetch prompt '%s' while executing run %s", prompt_name, run_id)
            prompt = None

        run_items = await self.list_run_items(run_id, user)
        for run_item in run_items:
            try:
                output_text = None
                if prompt:
                    try:
                        compiled = compile_prompt(prompt, **(run_item.input_vars or {}))
                        output_text = self._generate_with_gemini(compiled)
                    except Exception:
                        logger.exception(
                            "Failed to compile/generate prompt output for run %s item %s",
                            run_id,
                            run_item.id,
                        )
                        output_text = None
                if output_text is None:
                    output_text = json.dumps(run_item.input_vars or {}, ensure_ascii=True)

                run_item.output = output_text
                run_item.status = "completed"
                run_item.completed_at = datetime.now(timezone.utc)
            except Exception as e:
                logger.exception("Run item execution failed for run %s item %s", run_id, run_item.id)
                run_item.status = "failed"
                run_item.error_message = str(e)
                run_item.completed_at = datetime.now(timezone.utc)

        run.status = "completed"
        run.completed_at = datetime.now(timezone.utc)
        await self.session.commit()
        await self.session.refresh(run)
        return run

    def _run_langfuse_experiment(self, langfuse: Any, dataset: EvalDataset, run: EvalRun) -> None:
        # Prefer dataset.run_experiment (auto-creates dataset run in Langfuse)
        dataset_client = getattr(langfuse, "get_dataset", None)
        if dataset_client is None:
            raise ValueError("Langfuse dataset client not available")

        prompt_name = run.prompt_name or dataset.prompt_name
        def task(*, item, **kwargs):
            try:
                prompt = get_prompt(prompt_name, label="latest")
                if prompt:
                    compiled = compile_prompt(prompt, **(item.input or {}))
                    return self._generate_with_gemini(compiled)
            except Exception:
                logger.exception("Task generation failed for run %s item", run.id)
            return json.dumps(getattr(item, "input", {}) or {}, ensure_ascii=True)

        # Use Langfuse-hosted dataset by name and run the experiment
        lf_dataset = dataset_client(dataset.name)
        run_experiment = getattr(lf_dataset, "run_experiment", None)
        if run_experiment is None:
            raise ValueError("Langfuse dataset.run_experiment not available")
        result = run_experiment(
            name=f"{run.prompt_name}::{run.id}",
            description=f"Eval run {run.id}",
            task=task,
        )
        try:
            items = None
            if isinstance(result, dict):
                items = result.get("dataset_run_items") or result.get("items")
            else:
                items = getattr(result, "dataset_run_items", None) or getattr(result, "items", None)
            if items:
                for item in items:
                    trace_id = None
                    if isinstance(item, dict):
                        trace_id = item.get("trace_id")
                    else:
                        trace_id = getattr(item, "trace_id", None)
                    if trace_id:
                        self._score_trace_configs(langfuse, trace_id)
        except Exception as e:
            logger.warning("Failed to enqueue scores for experiment run: %s", e)


# ============================================================================
# Standalone Persona Generation Functions
# ============================================================================

# Few-shot examples for structured persona generation
PERSONA_EXAMPLES: List[Dict[str, str]] = [
    {
        "name": "Priya Raman",
        "title": "RevOps Manager",
        "age_range": "30-40",
        "company": "Northwind Logistics",
        "industry": "Logistics SaaS",
        "goal": "See a platform overview and the primary workflows the team would use day-to-day.",
        "pain_points": "Unsure which use case fits her team; tired of long sales pitches that skip the actual product.",
        "constraints": "Wants the demo to show the platform within the first few minutes; will disengage if the agent dwells on discovery.",
    },
    {
        "name": "Marcus Lee",
        "title": "SDR Team Lead",
        "age_range": "20-30",
        "company": "Brightline AI",
        "industry": "B2B SaaS",
        "goal": "Validate that CRM integration and automated booking work for a 12-person SDR team.",
        "pain_points": "Existing tooling does not sync cleanly with HubSpot; reps drop meetings due to manual handoffs.",
        "constraints": "Technically curious and will ask detailed integration questions; expects accurate, specific answers.",
    },
    {
        "name": "Elena Garcia",
        "title": "VP of Sales",
        "age_range": "40-50",
        "company": "Helios Mid-Market Co",
        "industry": "Mid-market SaaS",
        "goal": "Understand how to scale the demo process without hiring more BDRs.",
        "pain_points": "Pipeline coverage is shrinking and hiring is frozen; needs measurable ROI to justify any new tool.",
        "constraints": "Impatient; wants quantified value within the first 2 minutes and will skip past lengthy discovery.",
    },
    {
        "name": "Daniel Okafor",
        "title": "Chief Revenue Officer",
        "age_range": "40-50",
        "company": "Vertex Health Systems",
        "industry": "Healthcare technology",
        "goal": "Decide whether to pilot the platform across two regional sales teams.",
        "pain_points": "Inconsistent demo quality across reps; compliance review slows new tooling adoption.",
        "constraints": "Will push back on vague claims; expects references from regulated-industry customers.",
    },
]


async def gather_persona_generation_interviewer_context(
    session: AsyncSession,
    organization_id: str,
    interviewer_id: Optional[str] = None,
) -> str:
    """
    Gather onboarding interviewer context to guide eval persona generation.

    Returns an empty string when no suitable interviewer/session context exists.
    """
    try:
        org_uuid = UUID(str(organization_id))
    except ValueError:
        logger.info(
            "Skipping interviewer context for persona generation: organization_id '%s' is not a UUID",
            organization_id,
        )
        return ""

    selected_interviewer_uuid: Optional[UUID] = None
    if interviewer_id:
        try:
            selected_interviewer_uuid = UUID(str(interviewer_id))
        except ValueError as exc:
            raise ValueError("interviewer_id must be a valid UUID") from exc

    try:
        if selected_interviewer_uuid:
            interviewer_stmt = (
                select(OnboardingInterviewer)
                .where(
                    OnboardingInterviewer.id == selected_interviewer_uuid,
                    OnboardingInterviewer.organization_id == org_uuid,
                )
                .limit(1)
            )
            interviewer = (await session.execute(interviewer_stmt)).scalar_one_or_none()
        else:
            interviewer_stmt = (
                select(OnboardingInterviewer)
                .where(
                    OnboardingInterviewer.organization_id == org_uuid,
                    OnboardingInterviewer.is_active.is_(True),
                    OnboardingInterviewer.processing_status == "completed",
                )
                .order_by(OnboardingInterviewer.updated_at.desc())
                .limit(1)
            )
            interviewer = (await session.execute(interviewer_stmt)).scalar_one_or_none()
            if not interviewer:
                fallback_stmt = (
                    select(OnboardingInterviewer)
                    .where(
                        OnboardingInterviewer.organization_id == org_uuid,
                        OnboardingInterviewer.processing_status == "completed",
                    )
                    .order_by(OnboardingInterviewer.updated_at.desc())
                    .limit(1)
                )
                interviewer = (await session.execute(fallback_stmt)).scalar_one_or_none()

        if not interviewer:
            return ""

        sections: List[str] = []

        profile_stmt = (
            select(OnboardingInterviewerKnowledgeProfile)
            .where(OnboardingInterviewerKnowledgeProfile.interviewer_id == interviewer.id)
            .limit(1)
        )
        profile = (await session.execute(profile_stmt)).scalar_one_or_none()
        canonical_profile = profile.knowledge_profile if profile else {}
        facets = (
            canonical_profile.get("resolved_facets")
            if isinstance(canonical_profile, dict) else None
        ) or (interviewer.facets if isinstance(interviewer.facets, dict) else {})
        if facets:
            sections.append(
                "### Structured Business Facets\n"
                + json.dumps(facets, indent=2, ensure_ascii=True)
            )

        confirmed_topics = canonical_profile.get("confirmed_topic_summaries", {}) if isinstance(canonical_profile, dict) else {}
        if isinstance(confirmed_topics, dict) and confirmed_topics:
            topic_lines = []
            for topic_id, payload in list(confirmed_topics.items())[:8]:
                if not isinstance(payload, dict):
                    continue
                topic_name = payload.get("topic_name") or topic_id
                summary = str(payload.get("summary") or "").strip()
                if summary:
                    topic_lines.append(f"- {topic_name}: {summary}")
            if topic_lines:
                sections.append("### Canonical Interview Knowledge\n" + "\n".join(topic_lines))

        latest_session_stmt = (
            select(OnboardingInterviewerSession)
            .where(OnboardingInterviewerSession.interviewer_id == interviewer.id)
            .order_by(
                OnboardingInterviewerSession.updated_at.desc(),
                OnboardingInterviewerSession.created_at.desc(),
            )
            .limit(1)
        )
        latest_session = (await session.execute(latest_session_stmt)).scalar_one_or_none()

        if latest_session and latest_session.summary:
            sections.append(
                "### Latest Interview Summary\n"
                + str(latest_session.summary)
            )

        if latest_session:
            entries_stmt = (
                select(OnboardingInterviewerEntry)
                .where(OnboardingInterviewerEntry.session_id == latest_session.id)
                .order_by(OnboardingInterviewerEntry.sequence_number.desc())
            )
            entries = list((await session.execute(entries_stmt)).scalars().all())
            entries.reverse()

            transcript_lines: List[str] = []
            for entry in entries:
                content = str(entry.content or "").strip()
                if not content:
                    continue
                speaker = "Interviewer" if (entry.speaker or "").strip().lower() == "interviewer" else "User"
                transcript_lines.append(f"- {speaker}: {content}")

            if transcript_lines:
                sections.append("### Recent Interview Excerpt\n" + "\n".join(transcript_lines))

        context = "\n\n".join(sections).strip()
        if context:
            logger.info(
                "Loaded interviewer context for persona generation (org=%s, interviewer=%s, chars=%d)",
                organization_id,
                interviewer.id,
                len(context),
            )
        return context
    except ValueError:
        raise
    except Exception as exc:
        logger.warning("Failed to gather interviewer context for persona generation: %s", exc)
        return ""


def _build_persona_generation_prompt(
    num_personas: int,
    dataset_name: str,
    interviewer_context: str = "",
    user_description: str = "",
) -> str:
    # Build few-shot examples as JSON for clarity with the structured schema
    examples_str = json.dumps(PERSONA_EXAMPLES[:3], indent=2)
    cleaned_user_description = (user_description or "").strip()
    cleaned_name = (dataset_name or "").strip()
    cleaned_interviewer = interviewer_context.strip() if interviewer_context else ""

    # When the user has described a targeted segment, that constraint must come
    # first AND we need to swap the "vary across roles/industries" guidance for
    # "vary WITHIN the segment" — otherwise the LLM is primed to spread across
    # the role ladder before it ever sees the segment description.
    if cleaned_user_description:
        steering_block = (
            "TARGETED SEGMENT (the user's explicit definition of this population — this is a hard constraint):\n"
            f"\"{cleaned_user_description}\"\n\n"
            "Every persona you generate MUST fit inside this segment. Treat the role, seniority, "
            "industry, company-size, and buying-context cues in the description as binding — do "
            "not drift to other roles or industries.\n\n"
        )
        variation_instructions = (
            "Generate {num_personas} new, unique personas, all of whom fit the TARGETED SEGMENT above. "
            "Differentiate them WITHIN that segment by varying:\n"
            "- Personality and disposition (skeptical, eager, busy, analytical, defensive, collaborative)\n"
            "- Buying stage (early research, active evaluation, late-stage diligence, renewal)\n"
            "- Specific pain points and goals (different angles of the same underlying problem)\n"
            "- Seniority and company sub-segment within the stated range (not outside it)\n\n"
            "Do NOT vary the role or industry beyond what the segment description allows."
        ).format(num_personas=num_personas)
    else:
        steering_block = ""
        if cleaned_name:
            steering_block = (
                "DATASET THEME (soft steering hint — honor where it gives a clear signal, otherwise "
                "produce a varied, realistic spread):\n"
                f"\"{cleaned_name}\"\n\n"
            )
        variation_instructions = (
            f"Generate {num_personas} new, unique personas. Each persona must be different from the "
            "examples and from each other. Vary across:\n"
            "- Roles (e.g. IC, manager, director, VP, executive)\n"
            "- Industries (SaaS, healthcare, fintech, logistics, etc.)\n"
            "- Company sizes (startup, SMB, mid-market, enterprise)\n"
            "- Personality and buying stage (skeptical, eager, busy, analytical; early research vs active evaluation)"
        )

    context_block = ""
    if cleaned_interviewer:
        context_block = (
            "ONBOARDING INTERVIEW CONTEXT (organization-specific):\n"
            f"{cleaned_interviewer}\n\n"
            "Use this context to make personas realistic for the organization's market, "
            "customer profile, product shape, and sales motion. Do not copy context verbatim.\n\n"
        )

    age_options = ", ".join(f'"{v}"' for v in PERSONA_AGE_RANGES)

    return f"""You are an expert at creating structured synthetic-buyer personas for sales agent evaluation.

{steering_block}{variation_instructions}

{context_block}FEW-SHOT EXAMPLES (JSON):
{examples_str}

Return ONLY a JSON array of exactly {num_personas} persona objects. Each object MUST have these fields and no others:
- "name" (string, realistic full name)
- "title" (string, job title)
- "age_range" (string, one of: {age_options})
- "company" (string, plausible company name)
- "industry" (string, the company's industry)
- "goal" (string, what the buyer wants from the conversation; specific and actionable)
- "pain_points" (string, the concrete problem they are trying to solve)
- "constraints" (string, behavioral constraints or hard requirements that should shape how they engage)

IMPORTANT:
- Use the EXACT enum values listed above for "age_range" (case-sensitive).
- Make each persona realistic and internally consistent (title fits role, pain points fit role, etc.).
- Do NOT include any field other than the eight listed above.
- Return ONLY the JSON array, no surrounding prose or code fences."""


def _strip_json_code_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.split("\n")
    cleaned: list[str] = []
    in_block = False
    for line in lines:
        if line.startswith("```"):
            in_block = not in_block
            continue
        if in_block:
            cleaned.append(line)
    return "\n".join(cleaned).strip() or stripped


def _parse_personas_payload(raw_text: str, num_personas: int) -> List["GeneratedPersona"]:
    """Parse raw Gemini text into validated GeneratedPersona objects.

    Raises ValueError on unrecoverable parse/validation errors.
    """
    from pydantic import ValidationError as _ValidationError
    from .schemas import GeneratedPersona as _GeneratedPersona

    payload_text = _strip_json_code_fence(raw_text)
    try:
        payload = json.loads(payload_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"AI response was not valid JSON: {exc}") from exc

    if not isinstance(payload, list):
        raise ValueError("AI response must be a JSON array of persona objects")

    validated: List[_GeneratedPersona] = []
    errors: list[str] = []
    for idx, entry in enumerate(payload):
        if not isinstance(entry, dict):
            errors.append(f"item {idx}: not an object")
            continue
        try:
            validated.append(_GeneratedPersona.model_validate(entry))
        except _ValidationError as exc:
            errors.append(f"item {idx}: {exc.errors()[0].get('msg', 'invalid')}")

    if not validated:
        raise ValueError(
            "No valid personas in AI response"
            + (f" (errors: {'; '.join(errors[:3])})" if errors else "")
        )

    if errors:
        logger.warning(
            "Dropped %d invalid personas from AI response: %s",
            len(errors),
            "; ".join(errors[:3]),
        )

    return validated[:num_personas]


def generate_personas_with_gemini(
    num_personas: int,
    dataset_name: str,
    interviewer_context: str = "",
    user_description: str = "",
) -> List["GeneratedPersona"]:
    """Generate structured personas using Gemini, validated against the GeneratedPersona schema.

    Args:
        num_personas: Number of personas to generate (1-20 enforced upstream).
        dataset_name: Name of the dataset; used as a soft steering hint in the prompt.
        interviewer_context: Optional org-specific onboarding context.
        user_description: Optional user-supplied guidance for a targeted population.

    Returns:
        List of validated GeneratedPersona objects (length <= num_personas).

    Raises:
        ValueError: if Gemini is not configured, or if no valid personas can be parsed
            after one retry.
    """
    from google.genai import types as genai_types
    from .schemas import GeneratedPersona as _GeneratedPersona

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY not configured")

    client = genai.Client(api_key=api_key)
    prompt = _build_persona_generation_prompt(
        num_personas=num_personas,
        dataset_name=dataset_name,
        interviewer_context=interviewer_context,
        user_description=user_description,
    )

    generation_config = genai_types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=list[_GeneratedPersona],
    )

    last_error: Optional[Exception] = None
    raw_text = ""
    for attempt in (1, 2):
        try:
            response = client.models.generate_content(
                model=EVAL_PERSONA_MODEL,
                contents=prompt,
                config=generation_config,
            )
            raw_text = (response.text or "").strip()
            return _parse_personas_payload(raw_text, num_personas)
        except ValueError as exc:
            last_error = exc
            logger.warning(
                "Persona generation parse/validate failed on attempt %d: %s; raw=%s",
                attempt,
                exc,
                raw_text[:500],
            )
        except Exception as exc:  # network, SDK, quota, etc.
            last_error = exc
            logger.warning(
                "Persona generation call failed on attempt %d: %s",
                attempt,
                exc,
            )

    raise ValueError(
        f"Failed to generate personas after retry: {last_error}" if last_error
        else "Failed to generate personas"
    )
