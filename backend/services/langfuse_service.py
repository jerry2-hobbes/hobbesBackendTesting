"""
Langfuse observability service for LLM tracing and prompt management.

Provides centralized configuration and utilities for instrumenting LLM calls
across all services (Gemini, Claude, etc.), and managing prompts with versioning.

Environment variables:
    LANGFUSE_SECRET_KEY: Your Langfuse secret key (sk-lf-...)
    LANGFUSE_PUBLIC_KEY: Your Langfuse public key (pk-lf-...)
    LANGFUSE_BASE_URL: Langfuse base URL (defaults to https://cloud.langfuse.com)
    LANGFUSE_ENABLED: Set to "false" to disable tracing (defaults to "true")

Usage:
    from services.langfuse_service import trace_generation, get_langfuse, get_prompt

    # Simple tracing for completed LLM calls
    trace_generation(
        name="company-research",
        model="gemini-3.1-pro-preview",
        input={"prompt": prompt_text},
        output={"result": response_dict},
    )

    # Unified conversation tracing (Langfuse SDK)
    from services.langfuse_service import start_conversation_trace, end_conversation_trace

    # Start root trace at conversation begin
    root_trace = start_conversation_trace(
        session_id=str(call_id),
        user_id=email,
        metadata={"organization_id": org_id}
    )
    
    # Add conversation turns as children
    root_trace.add_conversation_turn(user_text, assistant_text)
    
    # Add tool calls as children
    root_trace.add_tool_call("show_video", inputs, outputs)
    
    # End trace with final transcript
    end_conversation_trace(root_trace, final_status="completed", full_transcript=[...])

    # Fetch and compile a prompt from Langfuse
    prompt = get_prompt("sales-agent-system", label="production")
    if prompt:
        compiled = compile_prompt(prompt, company_name="Acme", agent_name="Alex")
        # Use compiled prompt, and link to trace
        trace_generation(..., prompt=prompt)
"""

import asyncio
import os
import re
import logging
import atexit
import time
from datetime import datetime, timezone
from typing import Optional, Any, List, Dict
from uuid import UUID

from services.prompt_section_policy import get_langfuse_section_names

logger = logging.getLogger(__name__)

# Lazy-initialized Langfuse client
_langfuse_client = None
_langfuse_initialized = False

LIVE_TRACE_MIN_TURN_COUNT = 4
LIVE_TRACE_MIN_DURATION_SECONDS = 60.0


def _get_langfuse():
    """Get or initialize the Langfuse client singleton."""
    global _langfuse_client, _langfuse_initialized

    if _langfuse_initialized:
        return _langfuse_client

    _langfuse_initialized = True

    # Check for required environment variables (strip whitespace)
    secret_key = (os.getenv("LANGFUSE_SECRET_KEY") or "").strip()
    public_key = (os.getenv("LANGFUSE_PUBLIC_KEY") or "").strip()

    if not secret_key or not public_key:
        logger.info(
            "Langfuse not configured (missing LANGFUSE_SECRET_KEY or LANGFUSE_PUBLIC_KEY). "
            "LLM tracing disabled."
        )
        return None

    # Check if explicitly disabled
    if os.getenv("LANGFUSE_ENABLED", "true").lower() != "true":
        logger.info("Langfuse disabled via LANGFUSE_ENABLED=false")
        return None

    # Get base URL from env vars
    base_url = (os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST") or "https://cloud.langfuse.com").strip()

    try:
        from langfuse import Langfuse

        # Pass credentials directly to constructor instead of mutating os.environ
        _langfuse_client = Langfuse(
            secret_key=secret_key,
            public_key=public_key,
            host=base_url,
        )
        logger.info(f"Langfuse client initialized successfully (base_url: {base_url})")
        return _langfuse_client

    except Exception as e:
        logger.error(f"Failed to initialize Langfuse client: {e}")
        return None


def _shutdown_handler():
    """Flush Langfuse events on process exit."""
    global _langfuse_client
    if _langfuse_client:
        try:
            _langfuse_client.flush()
            logger.info("Langfuse events flushed on shutdown")
        except Exception as e:
            logger.warning(f"Failed to flush Langfuse on shutdown: {e}")


# Register shutdown handler
atexit.register(_shutdown_handler)


def init() -> bool:
    """
    Initialize Langfuse client at application startup.

    Call this in your FastAPI lifespan or startup event to:
    - Fail fast if configuration is wrong
    - Avoid blocking on first request
    - Log initialization status at startup

    Returns:
        True if initialized successfully, False if disabled or failed

    Example:
        # In FastAPI lifespan
        @asynccontextmanager
        async def lifespan(app: FastAPI):
            from services.langfuse_service import init as init_langfuse
            init_langfuse()  # Initialize at startup
            yield
    """
    client = _get_langfuse()
    return client is not None


def get_langfuse() -> Optional[Any]:
    """Get the Langfuse client instance (may be None if not configured)."""
    return _get_langfuse()


def trace_generation(
    name: str,
    model: str,
    input: Any,
    output: Any = None,
    usage: Optional[dict] = None,
    metadata: Optional[dict] = None,
    session_id: Optional[str] = None,
    user_id: Optional[str] = None,
    level: str = "DEFAULT",
    prompt: Optional[Any] = None,
    trace_type: Optional[str] = None,
):
    """
    Log a single LLM generation to Langfuse.

    Args:
        name: Name of the generation (e.g., "company-research", "suggestion-gen")
        model: Model identifier (e.g., "gemini-2.5-flash", "claude-opus-4-5")
        input: The input/prompt sent to the model
        output: The model's response
        usage: Token usage dict with keys like "input_tokens", "output_tokens", "total_tokens"
        metadata: Additional metadata to attach
        session_id: Optional session ID for grouping traces
        user_id: Optional user ID
        level: Log level - "DEBUG", "DEFAULT", "WARNING", "ERROR"
        prompt: Optional Langfuse prompt object to link to this generation
        trace_type: Optional trace type tag for filtering (e.g., "company_research", "voice_conversation")

    Example:
        trace_generation(
            name="gemini-research",
            model="gemini-3.1-pro-preview",
            input={"prompt": prompt_text},
            output={"result": response_dict},
            usage={"input_tokens": 100, "output_tokens": 50},
            metadata={"domain": "acme.com"},
            session_id=str(call_id),
        )
    """
    langfuse = _get_langfuse()
    if not langfuse:
        return None

    try:
        from langfuse import propagate_attributes

        # Convert usage keys to Langfuse format if provided
        usage_details = None
        if usage:
            usage_details = {}
            input_tokens = usage.get("input_tokens") or usage.get("prompt_tokens")
            output_tokens = usage.get("output_tokens") or usage.get("completion_tokens")

            if input_tokens is not None:
                usage_details["input"] = input_tokens
            if output_tokens is not None:
                usage_details["output"] = output_tokens

        # Build propagate_attributes kwargs (only include non-None values)
        # Always set trace_name so the trace gets the correct name even when
        # called inside an outer propagate_attributes context (e.g. during a
        # voice-call, where the outer context sets trace_name="pipecat-voice-call").
        propagate_kwargs = {"trace_name": name}
        if session_id:
            propagate_kwargs["session_id"] = session_id
        if user_id:
            propagate_kwargs["user_id"] = user_id

        # Merge trace_type into metadata if provided
        full_metadata = dict(metadata) if metadata else {}
        if trace_type:
            full_metadata["trace_type"] = trace_type

        # Use propagate_attributes for session_id and user_id
        with propagate_attributes(**propagate_kwargs):
            # Use context manager to create trace and generation
            with langfuse.start_as_current_observation(
                as_type="span",
                name=name,
            ) as trace:
                # Set input/output on trace level so they appear in dashboard
                trace.update(
                    input=input,
                    output=output,
                    metadata=full_metadata,
                )

                with langfuse.start_as_current_observation(
                    as_type="generation",
                    name=name,
                    model=model,
                ) as generation:
                    # Build update kwargs, only include prompt if provided
                    update_kwargs = {
                        "input": input,
                        "output": output,
                        "usage_details": usage_details,
                        "metadata": full_metadata,
                    }
                    if prompt is not None:
                        update_kwargs["prompt"] = prompt
                    generation.update(**update_kwargs)

        logger.debug(f"Langfuse trace created: {name} (model={model})")
        return True

    except Exception as e:
        logger.warning(f"Failed to log generation to Langfuse: {e}")
        return None


# =============================================================================
# UNIFIED CONVERSATION TRACING (Langfuse SDK)
# =============================================================================


class ConversationTrace:
    """
    Unified conversation trace for voice agent sessions.
    
    This class manages a single root trace that encompasses the entire conversation,
    with child observations for:
    - Individual conversation turns (user + assistant as single span)
    - Tool calls
    - LLM generations
    
    The trace output includes a complete transcript suitable for LLM-as-a-Judge evaluation.
    
    Usage:
        trace = start_conversation_trace(
            session_id=str(call_id),
            user_id=email,
            metadata={"organization_id": org_id}
        )
        
        # Add turns during conversation
        trace.add_conversation_turn("user question", "assistant response")
        trace.add_tool_call("show_video", {"query": "..."}, {"video_id": "..."})
        
        # End with final transcript
        end_conversation_trace(trace, status="completed")
    """
    
    def __init__(
        self,
        root_span: Any,
        langfuse_client: Any,
        session_id: str,
        user_id: Optional[str] = None,
        metadata: Optional[Dict] = None,
        propagate_ctx: Any = None,
    ):
        self._root_span = root_span
        self._langfuse = langfuse_client
        self._session_id = session_id
        self._user_id = user_id
        self._metadata = metadata or {}
        self._start_time = time.time()
        # The propagate_attributes context manager must stay open for the
        # lifetime of the trace so that update_trace(tags=...) works.
        self._propagate_ctx = propagate_ctx
        
        # Conversation tracking for transcript
        self._conversation_turns: List[Dict[str, Any]] = []
        self._tool_calls: List[Dict[str, Any]] = []
        self._turn_count = 0
        
        # Token usage accumulation
        self._total_input_tokens = 0
        self._total_output_tokens = 0
        
    @property
    def session_id(self) -> str:
        return self._session_id
    
    @property
    def root_span(self) -> Any:
        return self._root_span

    @property
    def metadata(self) -> Dict[str, Any]:
        return self._metadata
        
    def add_conversation_turn(
        self,
        user_text: str,
        assistant_text: str,
        model: str = "gemini-2.5-flash",
        input_tokens: int = 0,
        output_tokens: int = 0,
        metadata: Optional[Dict] = None,
    ) -> None:
        """
        Add a conversation turn (user message + assistant response) as a single child span.
        
        Args:
            user_text: The user's message/transcription
            assistant_text: The assistant's response
            model: LLM model used
            input_tokens: Token count for input
            output_tokens: Token count for output
            metadata: Additional metadata for this turn
        """
        if not self._root_span:
            return
            
        self._turn_count += 1
        turn_name = f"turn-{self._turn_count}"
        
        # Accumulate tokens
        self._total_input_tokens += input_tokens
        self._total_output_tokens += output_tokens
        
        # Store for transcript
        turn_data = {
            "turn": self._turn_count,
            "user": user_text,
            "assistant": assistant_text,
            "timestamp": time.time(),
        }
        self._conversation_turns.append(turn_data)
        
        try:
            # Create child span for this turn using the root span
            turn_span = self._root_span.start_observation(
                name=turn_name,
                as_type="generation",
                model=model,
            )
            
            turn_span.update(
                input={"role": "user", "content": user_text},
                output={"role": "assistant", "content": assistant_text},
                usage_details={
                    "input": input_tokens,
                    "output": output_tokens,
                } if input_tokens or output_tokens else None,
                metadata={
                    "turn_number": self._turn_count,
                    **(metadata or {}),
                },
            )
            
            # End the turn span immediately (it's complete)
            turn_span.end()
            
            logger.debug(f"Added conversation turn {self._turn_count} to trace {self._session_id}")
            
        except Exception as e:
            logger.warning(f"Failed to add conversation turn to Langfuse: {e}")

    def append_to_last_assistant_turn(
        self,
        assistant_text: str,
        *,
        separator: str = "\n\n",
    ) -> None:
        """Append continuation text to the most recent assistant turn in the transcript."""
        if not assistant_text or not self._conversation_turns:
            return

        last_turn = self._conversation_turns[-1]
        existing = str(last_turn.get("assistant") or "").strip()
        addition = str(assistant_text).strip()
        if not addition:
            return

        last_turn["assistant"] = f"{existing}{separator}{addition}" if existing else addition
    
    def add_tool_call(
        self,
        tool_name: str,
        inputs: Dict[str, Any],
        outputs: Dict[str, Any],
        duration_ms: Optional[int] = None,
        success: bool = True,
        metadata: Optional[Dict] = None,
    ) -> None:
        """
        Add a tool call as a child span of the conversation.
        
        Args:
            tool_name: Name of the tool (e.g., "show_video", "advanced_video_search")
            inputs: Tool input parameters
            outputs: Tool output/result
            duration_ms: Execution duration in milliseconds
            success: Whether the tool call succeeded
            metadata: Additional metadata
        """
        if not self._root_span:
            return
            
        # Store for transcript
        tool_data = {
            "tool": tool_name,
            "inputs": inputs,
            "outputs": outputs,
            "success": success,
            "timestamp": time.time(),
        }
        self._tool_calls.append(tool_data)
        
        try:
            # Create child span for tool call
            tool_span = self._root_span.start_observation(
                name=f"tool:{tool_name}",
                as_type="span",
            )
            
            tool_span.update(
                input=inputs,
                output=outputs,
                metadata={
                    "tool_name": tool_name,
                    "success": success,
                    "duration_ms": duration_ms,
                    **(metadata or {}),
                },
            )
            
            # End the tool span immediately
            tool_span.end()
            
            logger.debug(f"Added tool call '{tool_name}' to trace {self._session_id}")
            
        except Exception as e:
            logger.warning(f"Failed to add tool call to Langfuse: {e}")
    
    def get_full_transcript(self) -> List[Dict[str, Any]]:
        """
        Get the complete conversation transcript.
        
        Returns a list of turns with user/assistant text, suitable for
        LLM-as-a-Judge evaluation.
        """
        return self._conversation_turns.copy()
    
    def get_transcript_text(self) -> str:
        """
        Get the transcript as formatted text.
        
        Returns a human-readable transcript string.
        """
        lines = []
        for turn in self._conversation_turns:
            lines.append(f"User: {turn['user']}")
            lines.append(f"Assistant: {turn['assistant']}")
            lines.append("")  # Empty line between turns
        return "\n".join(lines).strip()
    
    def get_tool_calls(self) -> List[Dict[str, Any]]:
        """Get all tool calls made during the conversation."""
        return self._tool_calls.copy()
    
    def get_token_usage(self) -> Dict[str, int]:
        """Get accumulated token usage."""
        return {
            "input_tokens": self._total_input_tokens,
            "output_tokens": self._total_output_tokens,
            "total_tokens": self._total_input_tokens + self._total_output_tokens,
        }
    
    def update_token_usage(self, input_tokens: int = 0, output_tokens: int = 0) -> None:
        """Update accumulated token usage from external sources (e.g., metrics frames)."""
        self._total_input_tokens += input_tokens
        self._total_output_tokens += output_tokens


def _extract_org_id_from_metadata(metadata: object) -> Optional[str]:
    if isinstance(metadata, dict):
        org_val = metadata.get("organization_id")
        if org_val is None:
            return None
        return str(org_val)
    return None


def _coerce_trace_id(candidate: Any) -> Optional[str]:
    if isinstance(candidate, UUID):
        return str(candidate)
    if isinstance(candidate, str):
        cleaned = candidate.strip()
        return cleaned or None
    return None


def _trace_exists(trace_id: str) -> bool:
    langfuse = _get_langfuse()
    if not langfuse:
        return False

    try:
        trace_obj = langfuse.api.trace.get(trace_id)
        return trace_obj is not None
    except Exception:
        return False


def _find_trace_id_by_session_id(session_id: str) -> Optional[str]:
    langfuse = _get_langfuse()
    if not langfuse:
        return None

    traces: list[Any] = []
    try:
        # Prefer server-side filtering when supported.
        response = langfuse.api.trace.list(session_id=session_id, limit=5)
        traces = list(getattr(response, "data", None) or [])
    except Exception:
        try:
            response = langfuse.api.trace.list(limit=50)
            traces = [
                t
                for t in (getattr(response, "data", None) or [])
                if str(getattr(t, "session_id", "") or "") == session_id
            ]
        except Exception:
            return None

    if not traces:
        return None

    try:
        traces.sort(key=lambda t: str(getattr(t, "created_at", "") or ""), reverse=True)
    except Exception:
        pass

    return _coerce_trace_id(getattr(traces[0], "id", None))


def _find_trace_id_by_session_recording_id(
    session_recording_id: str,
    *,
    max_pages: int = 10,
    page_size: int = 100,
) -> Optional[str]:
    """
    Best-effort trace lookup by ``session_recording_id`` stored in trace metadata.

    We set ``session_recording_id`` in conversation trace metadata at call end.
    This allows post-processing jobs (session analytics) to reliably locate the
    root trace even when they only have the DB session recording UUID.
    """
    langfuse = _get_langfuse()
    if not langfuse:
        return None

    target = str(session_recording_id).strip()
    if not target:
        return None

    matches: list[Any] = []

    for page in range(1, max_pages + 1):
        try:
            response = langfuse.api.trace.list(limit=page_size, page=page)
            traces = list(getattr(response, "data", None) or [])
        except Exception:
            break

        if not traces:
            break

        for trace in traces:
            metadata = getattr(trace, "metadata", None) or {}
            if not isinstance(metadata, dict):
                continue
            if str(metadata.get("session_recording_id") or "").strip() == target:
                matches.append(trace)

        if len(traces) < page_size:
            break

    if not matches:
        return None

    try:
        matches.sort(
            key=lambda t: str(getattr(t, "timestamp", "") or ""),
            reverse=True,
        )
    except Exception:
        pass

    return _coerce_trace_id(getattr(matches[0], "id", None))


def _resolve_trace_id_for_conversation(trace: ConversationTrace) -> Optional[str]:
    root_trace_id = _coerce_trace_id(getattr(trace.root_span, "trace_id", None))
    if root_trace_id:
        return root_trace_id

    root_id = _coerce_trace_id(getattr(trace.root_span, "id", None))
    if root_id and _trace_exists(root_id):
        return root_id

    return _find_trace_id_by_session_id(trace.session_id)


def _resolve_trace_created_at(trace_id: str) -> datetime:
    try:
        from evaluators.langfuse_evaluator_service import get_trace

        trace = get_trace(trace_id)
        created_at = getattr(trace, "created_at", None) if trace is not None else None
        if isinstance(created_at, datetime):
            return created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
        if created_at:
            parsed = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except Exception as exc:
        logger.debug("Failed to resolve created_at for trace %s: %s", trace_id, exc)
    return datetime.now(timezone.utc)


def _set_conversation_trace_tags(trace: ConversationTrace, tags: list[str]) -> bool:
    """Best-effort trace tag persistence across Langfuse SDK variants."""
    if not tags:
        return False

    update_trace = getattr(trace.root_span, "update_trace", None)
    if callable(update_trace):
        update_trace(tags=tags)
        return True

    update_current_trace = getattr(trace._langfuse, "update_current_trace", None)
    if callable(update_current_trace):
        update_current_trace(tags=tags)
        return True

    trace_id = _resolve_trace_id_for_conversation(trace)
    if not trace_id:
        return False

    ingestion_helper = getattr(trace._langfuse, "_create_trace_tags_via_ingestion", None)
    if callable(ingestion_helper):
        ingestion_helper(trace_id=trace_id, tags=tags)
        return True

    api_trace = getattr(getattr(trace._langfuse, "api", None), "trace", None)
    update_method = getattr(api_trace, "update", None)
    if callable(update_method):
        update_method(id=trace_id, tags=tags)
        return True

    return False


def _is_langfuse_eval_score(score: dict[str, Any]) -> bool:
    source = score.get("source")
    source_value = getattr(source, "value", source)
    return str(source_value or "").upper() == "EVAL"


def _get_live_baseline_reconciliation_delays() -> list[int]:
    raw = (os.getenv("LIVE_BASELINE_RECONCILIATION_DELAYS_SECONDS") or "120,600").strip()
    if not raw:
        return []

    delays: list[int] = []
    for value in raw.split(","):
        token = value.strip()
        if not token:
            continue
        try:
            parsed = int(token)
        except ValueError:
            logger.warning("Ignoring invalid LIVE_BASELINE_RECONCILIATION_DELAYS_SECONDS value '%s'", token)
            continue
        if parsed <= 0:
            continue
        delays.append(parsed)
    return sorted(set(delays))


def _normalize_trace_tags(tags: Any) -> set[str]:
    if not tags:
        return set()
    if isinstance(tags, str):
        values = tags.split(",")
    elif isinstance(tags, (list, tuple, set)):
        values = tags
    else:
        return set()
    return {str(tag).strip() for tag in values if str(tag).strip()}


def _should_skip_live_trace_scoring(*, input_vars: dict[str, Any]) -> tuple[bool, str | None]:
    metadata = input_vars.get("metadata")
    metadata_dict = metadata if isinstance(metadata, dict) else {}

    turn_count = int(input_vars.get("turn_count") or metadata_dict.get("turn_count") or 0)
    duration_seconds = float(
        input_vars.get("duration_seconds")
        or metadata_dict.get("duration_seconds")
        or 0.0
    )
    tags = _normalize_trace_tags(input_vars.get("tags"))

    if turn_count < LIVE_TRACE_MIN_TURN_COUNT:
        return True, f"turn_count={turn_count} below minimum {LIVE_TRACE_MIN_TURN_COUNT}"

    if duration_seconds < LIVE_TRACE_MIN_DURATION_SECONDS:
        return True, (
            f"duration_seconds={duration_seconds:.1f} below minimum "
            f"{LIVE_TRACE_MIN_DURATION_SECONDS:.1f}"
        )

    if "trace_quality:bronze" in tags and "qualification:unknown" in tags:
        return True, "trace tagged as low-engagement bronze and unknown qualification"

    return False, None


async def _persist_live_baseline_scores(
    *,
    trace_id: str,
    organization_id: str,
    expected_scores: int = 1,
    trace_created_at: datetime,
) -> None:
    try:
        from db.postgres.postgres_session import get_postgres_session
        from evals.performance_service import PerformanceService
        from evaluators.langfuse_evaluator_service import get_trace_scores
    except Exception as exc:
        logger.warning("Baseline performance persistence import failed: %s", exc)
        return

    timeout_seconds = max(int(os.getenv("LIVE_BASELINE_SCORE_POLL_TIMEOUT_SECONDS", "180")), 10)
    poll_interval = max(int(os.getenv("LIVE_BASELINE_SCORE_POLL_INTERVAL_SECONDS", "5")), 1)
    settle_seconds = max(
        int(os.getenv("LIVE_BASELINE_SCORE_SETTLE_SECONDS", str(poll_interval * 4))),
        poll_interval * 2,
    )
    idle_timeout_seconds = max(
        int(
            os.getenv(
                "LIVE_BASELINE_SCORE_IDLE_TIMEOUT_SECONDS",
                str(max(settle_seconds * 2, 15)),
            )
        ),
        poll_interval,
    )
    deadline = time.time() + timeout_seconds
    idle_deadline = time.time() + min(idle_timeout_seconds, timeout_seconds)
    best_scores: list[dict[str, Any]] = []
    stable_polls = 0
    previous_keys: set[str] = set()
    timeout_backoff_seconds = poll_interval
    last_growth_at: float | None = None
    while time.time() < deadline:
        try:
            fetched_scores = await asyncio.to_thread(get_trace_scores, trace_id)
        except Exception as exc:
            logger.warning(
                "Transient baseline score fetch failure for trace %s: %s",
                trace_id,
                exc,
            )
            await asyncio.sleep(min(timeout_backoff_seconds, max(deadline - time.time(), 0)))
            timeout_backoff_seconds = min(timeout_backoff_seconds * 2, 30)
            continue

        if not fetched_scores and time.time() < deadline:
            await asyncio.sleep(poll_interval)
            continue

        timeout_backoff_seconds = poll_interval
        current_scores = [
            score for score in fetched_scores
            if score.get("name")
            and score.get("value") is not None
            and _is_langfuse_eval_score(score)
        ]
        if not current_scores and not best_scores and time.time() >= idle_deadline:
            logger.info(
                "Stopping baseline score polling for trace %s after %.1fs without any EVAL scores",
                trace_id,
                idle_timeout_seconds,
            )
            break

        current_keys = {str(score.get("name")) for score in current_scores}
        if len(current_scores) > len(best_scores):
            best_scores = current_scores
            stable_polls = 0
            previous_keys = current_keys
            last_growth_at = time.time()
        elif current_scores and current_keys == previous_keys:
            stable_polls += 1
        else:
            stable_polls = 0
            previous_keys = current_keys

        unknown_expected_count = expected_scores <= 1
        if unknown_expected_count:
            if (
                best_scores
                and stable_polls >= 2
                and last_growth_at is not None
                and (time.time() - last_growth_at) >= settle_seconds
            ):
                break
        else:
            if len(best_scores) >= expected_scores and stable_polls >= 2:
                break
        await asyncio.sleep(poll_interval)

    if not best_scores:
        return

    score_events = []
    for score in best_scores:
        score_value = score.get("value")
        evaluator_name = str(score.get("name") or "").strip()
        if score_value is None or not evaluator_name:
            continue
        score_created_at = score.get("created_at")
        parsed_created_at = None
        if score_created_at:
            try:
                parsed_created_at = datetime.fromisoformat(str(score_created_at).replace("Z", "+00:00"))
                if parsed_created_at.tzinfo is None:
                    parsed_created_at = parsed_created_at.replace(tzinfo=timezone.utc)
            except ValueError:
                parsed_created_at = None
        score_events.append(
            {
                "trace_id": trace_id,
                "evaluator_name": evaluator_name,
                "score_value": score_value,
                "reasoning": score.get("comment"),
                "trace_created_at": trace_created_at,
                "score_created_at": parsed_created_at,
                "data_source": "live",
            }
        )

    if not score_events:
        return

    async with get_postgres_session() as db_session:
        performance_service = PerformanceService(db_session)
        await performance_service.persist_baseline_score_events(
            organization_id=organization_id,
            score_events=score_events,
        )
        await db_session.commit()
        logger.info(
            "Persisted %d baseline evaluator score(s) for trace %s (org=%s)",
            len(score_events),
            trace_id,
            organization_id,
        )


async def _maybe_persist_live_baseline_scores(
    *,
    trace_id: str,
    organization_id: str | None,
    should_persist_baseline_scores: bool,
    trace_created_at: datetime,
) -> None:
    if not organization_id or not should_persist_baseline_scores:
        return

    await _persist_live_baseline_scores(
        trace_id=trace_id,
        organization_id=organization_id,
        expected_scores=0,
        trace_created_at=trace_created_at,
    )


async def _reconcile_live_baseline_scores_after_delay(
    *,
    trace_id: str,
    organization_id: str,
    trace_created_at: datetime,
    delay_seconds: int,
) -> None:
    try:
        await asyncio.sleep(delay_seconds)
        await _persist_live_baseline_scores(
            trace_id=trace_id,
            organization_id=organization_id,
            expected_scores=0,
            trace_created_at=trace_created_at,
        )
    except Exception as exc:
        logger.warning(
            "Delayed baseline reconciliation failed for trace %s after %ss: %s",
            trace_id,
            delay_seconds,
            exc,
        )


def _schedule_live_baseline_reconciliations(
    *,
    trace_id: str,
    organization_id: str | None,
    should_persist_baseline_scores: bool,
    trace_created_at: datetime,
) -> None:
    if not organization_id or not should_persist_baseline_scores:
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    for delay_seconds in _get_live_baseline_reconciliation_delays():
        task = loop.create_task(
            _reconcile_live_baseline_scores_after_delay(
                trace_id=trace_id,
                organization_id=organization_id,
                trace_created_at=trace_created_at,
                delay_seconds=delay_seconds,
            )
        )
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())


async def _persist_live_custom_scores(
    *,
    trace_id: str,
    organization_id: str,
    trace_created_at: datetime,
    trace_scores: list[dict[str, Any]],
) -> None:
    score_events = [
        {
            "trace_id": trace_id,
            "score_name": score.get("score_name"),
            "score_value": score.get("score_value"),
            "reasoning": score.get("reasoning"),
            "criterion_key": score.get("criterion_key"),
            "criterion_name": score.get("criterion_name"),
            "set_id": score.get("custom_eval_set_id"),
            "version_id": score.get("custom_eval_set_version_id"),
            "pass_threshold": score.get("pass_threshold"),
            "trace_created_at": trace_created_at,
            "data_source": "live",
            "source_run_id": None,
        }
        for score in trace_scores
        if score.get("score_value") is not None
    ]
    if not score_events:
        return

    try:
        from db.postgres.postgres_session import get_postgres_session
        from evals.performance_service import PerformanceService

        async with get_postgres_session() as db_session:
            performance_service = PerformanceService(db_session)
            await performance_service.persist_score_events(
                organization_id=organization_id,
                score_events=score_events,
            )
            await db_session.commit()
    except Exception as exc:
        logger.warning(
            "Failed to persist custom live performance scores for trace %s: %s",
            trace_id,
            exc,
        )


async def _run_trace_end_background_scoring(
    *,
    trace_id: str,
    organization_id: Optional[str],
    transcript_text: str,
    input_vars: dict[str, Any],
) -> None:
    trace_created_at = await asyncio.to_thread(_resolve_trace_created_at, trace_id)
    should_persist_baseline_scores = os.getenv("EVAL_AUTO_SCORE_ON_TRACE_END", "true").lower() == "true"
    _schedule_live_baseline_reconciliations(
        trace_id=trace_id,
        organization_id=organization_id,
        should_persist_baseline_scores=should_persist_baseline_scores,
        trace_created_at=trace_created_at,
    )

    if os.getenv("CUSTOM_EVAL_AUTO_SCORE_ON_TRACE_END", "true").lower() != "true":
        await _maybe_persist_live_baseline_scores(
            trace_id=trace_id,
            organization_id=organization_id,
            should_persist_baseline_scores=should_persist_baseline_scores,
            trace_created_at=trace_created_at,
        )
        return

    if not organization_id:
        return

    try:
        from db.postgres.postgres_session import get_postgres_session
        from evals.custom_eval_service import CustomEvalService
    except Exception as exc:
        logger.warning("Custom evaluator background scoring import failed: %s", exc)
        return

    try:
        async with get_postgres_session() as db_session:
            custom_eval_service = CustomEvalService(db_session)
            trace_scores = await custom_eval_service.evaluate_trace_with_active_evaluators(
                organization_id=organization_id,
                output_text=transcript_text,
                input_vars=input_vars,
            )
    except Exception as exc:
        logger.warning(
            "Failed to evaluate custom scorers for org %s trace %s: %s",
            organization_id,
            trace_id,
            exc,
        )
        await _maybe_persist_live_baseline_scores(
            trace_id=trace_id,
            organization_id=organization_id,
            should_persist_baseline_scores=should_persist_baseline_scores,
            trace_created_at=trace_created_at,
        )
        return

    if not trace_scores:
        await _maybe_persist_live_baseline_scores(
            trace_id=trace_id,
            organization_id=organization_id,
            should_persist_baseline_scores=should_persist_baseline_scores,
            trace_created_at=trace_created_at,
        )
        return

    langfuse = _get_langfuse()
    if not langfuse:
        await _persist_live_custom_scores(
            trace_id=trace_id,
            organization_id=organization_id,
            trace_created_at=trace_created_at,
            trace_scores=trace_scores,
        )
        await _maybe_persist_live_baseline_scores(
            trace_id=trace_id,
            organization_id=organization_id,
            should_persist_baseline_scores=should_persist_baseline_scores,
            trace_created_at=trace_created_at,
        )
        return

    create_score = getattr(langfuse, "create_score", None) or getattr(langfuse, "score", None)
    if not create_score:
        logger.warning("Langfuse SDK does not support create_score for custom eval scoring")
        await _persist_live_custom_scores(
            trace_id=trace_id,
            organization_id=organization_id,
            trace_created_at=trace_created_at,
            trace_scores=trace_scores,
        )
        await _maybe_persist_live_baseline_scores(
            trace_id=trace_id,
            organization_id=organization_id,
            should_persist_baseline_scores=should_persist_baseline_scores,
            trace_created_at=trace_created_at,
        )
        return

    created = 0
    for score in trace_scores:
        value = score.get("score_value")
        if value is None:
            continue

        score_name = str(score.get("score_name") or "").strip()
        if not score_name:
            continue

        try:
            await asyncio.to_thread(
                create_score,
                trace_id=trace_id,
                name=score_name,
                value=value,
                data_type="NUMERIC",
                comment=(score.get("reasoning") or "")[:500],
                score_id=f"{trace_id}:{score_name}",
            )
            created += 1
        except Exception as exc:
            logger.warning(
                "Failed to create custom score for trace %s (%s): %s",
                trace_id,
                score_name,
                exc,
            )

    if created > 0:
        logger.info(
            "Created %d custom evaluator score(s) for trace %s (org=%s)",
            created,
            trace_id,
            organization_id,
        )
        # Flush to ensure scores are sent to Langfuse before the task ends
        try:
            langfuse.flush()
        except Exception:
            pass

    await _persist_live_custom_scores(
        trace_id=trace_id,
        organization_id=organization_id,
        trace_created_at=trace_created_at,
        trace_scores=trace_scores,
    )

    await _maybe_persist_live_baseline_scores(
        trace_id=trace_id,
        organization_id=organization_id,
        should_persist_baseline_scores=should_persist_baseline_scores,
        trace_created_at=trace_created_at,
    )


def _schedule_trace_background_scoring(
    *,
    trace_id: str,
    organization_id: Optional[str],
    transcript_text: str,
    input_vars: dict[str, Any],
) -> None:
    if not trace_id:
        return

    should_skip, skip_reason = _should_skip_live_trace_scoring(input_vars=input_vars)
    if should_skip:
        logger.info(
            "Skipping live trace scoring for trace %s: %s",
            trace_id,
            skip_reason,
        )
        return

    coroutine = _run_trace_end_background_scoring(
        trace_id=trace_id,
        organization_id=organization_id,
        transcript_text=transcript_text,
        input_vars=input_vars,
    )
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(coroutine)
    except RuntimeError:
        # Fallback for non-async contexts (scripts/tests).
        try:
            asyncio.run(coroutine)
        except Exception as exc:
            logger.warning("Trace background scoring fallback failed: %s", exc)


def sync_session_summary_classification_to_langfuse(
    *,
    session_recording_id: str,
    organization_id: str,
    classification: Dict[str, Any],
    trace_id: Optional[str] = None,
    summary_version: int = 1,
    qualification_reason: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Project DB session-summary classification markers onto a Langfuse trace.

    Because the v3 Trace API currently supports list/get/delete only, we store
    these markers as idempotent trace-level scores (categorical + numeric),
    keyed by deterministic ``score_id`` values.
    """
    langfuse = _get_langfuse()
    if not langfuse:
        return {
            "success": False,
            "trace_id": None,
            "error": "Langfuse unavailable",
            "scores_created": 0,
        }

    create_score = getattr(langfuse, "create_score", None) or getattr(langfuse, "score", None)
    if not create_score:
        return {
            "success": False,
            "trace_id": None,
            "error": "Langfuse create_score unavailable",
            "scores_created": 0,
        }

    resolved_trace_id = (
        _coerce_trace_id(trace_id)
        or _find_trace_id_by_session_recording_id(str(session_recording_id))
    )
    if not resolved_trace_id:
        return {
            "success": False,
            "trace_id": None,
            "error": "Unable to resolve trace_id for session recording",
            "scores_created": 0,
        }

    markers: list[tuple[str, Optional[str], Optional[str]]] = [
        (
            "session_summary.qualification_status",
            str(classification.get("qualification_status") or "").strip().lower() or None,
            qualification_reason,
        ),
        (
            "session_summary.effective_qualification_status",
            str(classification.get("effective_qualification_status") or "").strip().lower() or None,
            qualification_reason,
        ),
        (
            "session_summary.booked_status",
            str(classification.get("booked_status") or "").strip().lower() or None,
            None,
        ),
        (
            "session_summary.session_status",
            str(classification.get("session_status") or "").strip().lower() or None,
            None,
        ),
        (
            "session_summary.buying_intent",
            str(classification.get("buying_intent") or "").strip().lower() or None,
            None,
        ),
        (
            "session_summary.engagement_level",
            str(classification.get("engagement_level") or "").strip().lower() or None,
            None,
        ),
    ]

    created = 0
    errors: list[str] = []

    # Version marker (numeric) makes logic-version audits straightforward.
    version_score_id = f"{resolved_trace_id}:session_summary.version:v{summary_version}"
    try:
        create_score(
            trace_id=resolved_trace_id,
            name="session_summary.version",
            value=float(summary_version),
            data_type="NUMERIC",
            score_id=version_score_id,
            metadata={
                "session_recording_id": str(session_recording_id),
                "organization_id": str(organization_id),
                "summary_version": int(summary_version),
            },
            timestamp=datetime.now(timezone.utc),
        )
        created += 1
    except Exception as exc:
        message = str(exc)
        if "already exists" not in message.lower():
            errors.append(f"session_summary.version: {message}")

    for marker_name, marker_value, marker_comment in markers:
        if not marker_value:
            continue
        score_id = f"{resolved_trace_id}:{marker_name}:v{summary_version}"
        try:
            create_score(
                trace_id=resolved_trace_id,
                name=marker_name,
                value=marker_value,
                data_type="CATEGORICAL",
                score_id=score_id,
                comment=marker_comment or None,
                metadata={
                    "session_recording_id": str(session_recording_id),
                    "organization_id": str(organization_id),
                    "summary_version": int(summary_version),
                },
                timestamp=datetime.now(timezone.utc),
            )
            created += 1
        except Exception as exc:
            message = str(exc)
            if "already exists" in message.lower():
                continue
            errors.append(f"{marker_name}: {message}")

    if errors:
        return {
            "success": False,
            "trace_id": resolved_trace_id,
            "error": "; ".join(errors[:3]),
            "scores_created": created,
        }

    return {
        "success": True,
        "trace_id": resolved_trace_id,
        "error": None,
        "scores_created": created,
    }


def start_conversation_trace(
    session_id: str,
    name: str = "pipecat-voice-call",
    user_id: Optional[str] = None,
    metadata: Optional[Dict] = None,
) -> Optional[ConversationTrace]:
    """
    Start a unified conversation trace using the Langfuse SDK.
    
    Creates a root span that will contain all conversation turns, tool calls,
    and LLM generations as children. Use this at the start of a voice call.
    
    Args:
        session_id: Unique session identifier (use call_id)
        name: Name for the trace (default "pipecat-voice-call")
        user_id: Optional user identifier (email)
        metadata: Additional metadata (organization_id, etc.)
    
    Returns:
        ConversationTrace object to manage the trace, or None if Langfuse unavailable
    
    Example:
        trace = start_conversation_trace(
            session_id=str(call_id),
            user_id=email,
            metadata={"organization_id": str(org_id)}
        )
    """
    langfuse = _get_langfuse()
    if not langfuse:
        logger.debug("Langfuse not available - conversation trace disabled")
        return None
    
    try:
        from langfuse import propagate_attributes
        
        # Build propagate kwargs — trace_name sets the Langfuse trace name
        propagate_kwargs = {"session_id": session_id, "trace_name": name}
        if user_id:
            propagate_kwargs["user_id"] = user_id
        
        # Keep propagate_attributes context open for the trace lifetime
        # so that update_trace(tags=...) works later in end_conversation_trace.
        # The context is stored and exited when the trace ends.
        propagate_ctx = propagate_attributes(**propagate_kwargs)
        propagate_ctx.__enter__()
        
        root_span = langfuse.start_observation(
            name=name,
            as_type="span",
        )
        
        root_span.update(
            input={"session_start": True, "session_id": session_id},
            metadata={
                "session_id": session_id,
                "user_id": user_id,
                "trace_type": "voice_conversation",
                **(metadata or {}),
            },
        )
        
        trace = ConversationTrace(
            root_span=root_span,
            langfuse_client=langfuse,
            session_id=session_id,
            user_id=user_id,
            metadata=metadata,
            propagate_ctx=propagate_ctx,
        )
        
        logger.info(f"Started conversation trace for session {session_id}")
        return trace
        
    except Exception as e:
        logger.warning(f"Failed to start conversation trace: {e}")
        return None


def end_conversation_trace(
    trace: Optional[ConversationTrace],
    status: str = "completed",
    error: Optional[str] = None,
    system_instruction: Optional[str] = None,
    model: str = "gemini-2.5-flash",
    additional_metadata: Optional[Dict] = None,
    tags: Optional[List[str]] = None,
) -> Optional[str]:
    """
    End a conversation trace with final data.
    
    Updates the root span with the complete transcript and closes it.
    The output will contain the full conversation suitable for evaluation.
    
    Args:
        trace: ConversationTrace object from start_conversation_trace()
        status: Final status ("completed", "error", "cancelled")
        error: Error message if status is "error"
        system_instruction: The system prompt used for the conversation
        model: LLM model used
        additional_metadata: Any additional metadata to include
        tags: Optional list of tags to attach to the trace (e.g. ["qualification:qualified"])
    """
    if not trace or not trace.root_span:
        logger.debug("No trace to end")
        return None
    
    try:
        # Get final data
        transcript = trace.get_full_transcript()
        transcript_text = trace.get_transcript_text()
        tool_calls = trace.get_tool_calls()
        token_usage = trace.get_token_usage()
        duration_seconds = time.time() - trace._start_time
        
        # Tags are a trace-level attribute in Langfuse (not observation-level).
        # Set tags FIRST (before the heavy metadata update) so they are persisted
        # even if the span update below raises on a serialization edge-case.
        if tags:
            try:
                if _set_conversation_trace_tags(trace, tags):
                    logger.debug(f"Set trace tags: {tags}")
                else:
                    logger.warning("Failed to set trace tags %s: no supported Langfuse tag update path", tags)
            except Exception as tag_err:
                logger.warning(f"Failed to set trace tags {tags}: {tag_err}")

        # Build final output for LLM-as-a-Judge evaluation
        final_output = {
            "status": status,
            "error": error,
            "transcript": transcript,
            "transcript_text": transcript_text,
            "tool_calls": tool_calls,
            "turn_count": len(transcript),
            "tool_call_count": len(tool_calls),
            "duration_seconds": round(duration_seconds, 2),
        }
        
        # Build final input
        final_input = {
            "system_instruction": system_instruction,
            "model": model,
            "session_id": trace.session_id,
        }
        
        # Update root span with final data
        update_kwargs = {
            "input": final_input,
            "output": final_output,
            "metadata": {
                "status": status,
                "turn_count": len(transcript),
                "tool_call_count": len(tool_calls),
                "duration_seconds": round(duration_seconds, 2),
                "model": model,
                **(additional_metadata or {}),
            },
        }

        try:
            trace.root_span.update(**update_kwargs)
        except Exception as span_err:
            logger.warning(f"Failed to update root span metadata: {span_err}")
        
        # End the root span
        trace.root_span.end()
        
        # Exit the propagate_attributes context now that the trace is complete
        if trace._propagate_ctx is not None:
            try:
                trace._propagate_ctx.__exit__(None, None, None)
            except Exception as ctx_err:
                logger.debug(f"propagate_attributes context exit: {ctx_err}")
        
        # Flush to ensure data is sent
        langfuse = _get_langfuse()
        if langfuse:
            langfuse.flush()

        trace_id = _resolve_trace_id_for_conversation(trace)
        if trace_id:
            organization_id = (
                _extract_org_id_from_metadata(additional_metadata)
                or _extract_org_id_from_metadata(trace.metadata)
            )
            _schedule_trace_background_scoring(
                trace_id=trace_id,
                organization_id=organization_id,
                transcript_text=transcript_text,
                input_vars={
                    "session_id": trace.session_id,
                    "model": model,
                    "status": status,
                    "turn_count": len(transcript),
                    "tool_call_count": len(tool_calls),
                    "duration_seconds": round(duration_seconds, 2),
                    "tags": tags or [],
                    "metadata": additional_metadata or {},
                },
            )
        else:
            logger.debug(
                "Skipped background trace scoring because trace_id could not be resolved (session=%s)",
                trace.session_id,
            )

        logger.info(
            f"Ended conversation trace for session {trace.session_id}: "
            f"{len(transcript)} turns, {len(tool_calls)} tool calls, "
            f"{duration_seconds:.1f}s duration"
        )
        return trace_id
        
    except Exception as e:
        logger.warning(f"Failed to end conversation trace: {e}")
        return None


def flush():
    """Flush any pending Langfuse events (sync). Call this before shutdown."""
    langfuse = _get_langfuse()
    if langfuse:
        try:
            langfuse.flush()
        except Exception as e:
            logger.warning(f"Failed to flush Langfuse events: {e}")


async def flush_async():
    """Flush any pending Langfuse events (async). Use in async contexts to avoid blocking."""
    import asyncio
    langfuse = _get_langfuse()
    if langfuse:
        try:
            await asyncio.to_thread(langfuse.flush)
        except Exception as e:
            logger.warning(f"Failed to flush Langfuse events: {e}")


# =============================================================================
# TOKEN USAGE EXTRACTION UTILITIES
# =============================================================================


def extract_gemini_usage(response) -> Optional[dict]:
    """
    Extract token usage from a Gemini API response.

    Args:
        response: Gemini GenerateContentResponse object

    Returns:
        Dict with input_tokens, output_tokens, total_tokens or None
    """
    if not hasattr(response, 'usage_metadata') or not response.usage_metadata:
        return None

    usage_metadata = response.usage_metadata
    return {
        "input_tokens": getattr(usage_metadata, 'prompt_token_count', None),
        "output_tokens": getattr(usage_metadata, 'candidates_token_count', None),
        "total_tokens": getattr(usage_metadata, 'total_token_count', None),
    }


def extract_anthropic_usage(response) -> Optional[dict]:
    """
    Extract token usage from an Anthropic API response.

    Args:
        response: Anthropic Message response object

    Returns:
        Dict with input_tokens, output_tokens, total_tokens or None
    """
    if not hasattr(response, 'usage') or not response.usage:
        return None

    usage = response.usage
    input_tokens = getattr(usage, 'input_tokens', None) or 0
    output_tokens = getattr(usage, 'output_tokens', None) or 0
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }


# =============================================================================
# TOOL CALL TRACING
# =============================================================================


def trace_tool_call(
    tool_name: str,
    input: dict,
    output: dict,
    session_id: Optional[str] = None,
    duration_ms: Optional[int] = None,
    success: bool = True,
    metadata: Optional[dict] = None,
):
    """
    Log a tool call to Langfuse as a span.

    Args:
        tool_name: Name of the tool (e.g., "show_video", "navigate_slide", "show_documentation")
        input: Tool input parameters
        output: Tool result/output
        session_id: Session/call ID for grouping
        duration_ms: Optional duration in milliseconds
        success: Whether the tool call succeeded
        metadata: Additional metadata (content_id, content_type, etc.)

    Example:
        trace_tool_call(
            tool_name="advanced_video_search",
            input={"query": "how to create account"},
            output={"video_id": "abc123", "segment_label": "Account Creation"},
            session_id=str(call_id),
            metadata={
                "content_type": "video_segment",
                "content_id": "abc123",
                "organization_id": str(org_id),
            }
        )
    """
    langfuse = _get_langfuse()
    if not langfuse:
        return None

    try:
        from langfuse import propagate_attributes

        # Build propagate_attributes kwargs
        propagate_kwargs = {}
        if session_id:
            propagate_kwargs["session_id"] = session_id

        # Merge metadata with success flag
        full_metadata = {
            "success": success,
            "tool_type": "function_call",
            **(metadata or {}),
        }
        if duration_ms is not None:
            full_metadata["duration_ms"] = duration_ms

        with propagate_attributes(**propagate_kwargs):
            with langfuse.start_as_current_observation(
                as_type="span",
                name=f"tool:{tool_name}",
            ) as span:
                span.update(
                    input=input,
                    output=output,
                    metadata=full_metadata,
                )

        logger.debug(f"Langfuse tool trace: {tool_name} (success={success})")
        return True

    except Exception as e:
        logger.warning(f"Failed to trace tool call to Langfuse: {e}")
        return None


def trace_content_shown(
    content_type: str,
    content_id: str,
    content_title: str,
    session_id: Optional[str] = None,
    metadata: Optional[dict] = None,
):
    """
    Log when content is shown to the user.

    This is a convenience wrapper around trace_tool_call for tracking
    content delivery (videos, slides, documentation).

    Args:
        content_type: Type of content ("video_segment", "slide", "documentation")
        content_id: Unique identifier for the content
        content_title: Human-readable title/label
        session_id: Session/call ID
        metadata: Additional metadata

    Example:
        trace_content_shown(
            content_type="video_segment",
            content_id="seg_abc123",
            content_title="Account Creation Tutorial",
            session_id=str(call_id),
            metadata={"video_id": "vid_xyz", "segment_index": 3}
        )
    """
    return trace_tool_call(
        tool_name=f"show_{content_type}",
        input={"content_id": content_id, "title": content_title},
        output={"shown": True},
        session_id=session_id,
        success=True,
        metadata={
            "content_type": content_type,
            "content_id": content_id,
            "content_title": content_title,
            **(metadata or {}),
        },
    )


# =============================================================================
# PROMPT MANAGEMENT
# =============================================================================


def get_prompt(
    name: str,
    label: Optional[str] = None,
    version: Optional[int] = None,
    fallback: Optional[str] = None,
    cache_ttl_seconds: int = 60,
) -> Optional[Any]:
    """
    Fetch a prompt from Langfuse.

    Args:
        name: The prompt name in Langfuse
        label: Optional label to fetch (e.g., "production", "staging")
        version: Optional specific version number
        fallback: Optional fallback text if prompt not found
        cache_ttl_seconds: Cache TTL in seconds (default 1 minute)

    Returns:
        Langfuse prompt object, or None if not found and no fallback

    Example:
        prompt = get_prompt("sales-agent-system", label="production")
        if prompt:
            compiled = compile_prompt(prompt, company_name="Acme")
    """
    langfuse = _get_langfuse()
    if not langfuse:
        return None

    try:
        # Build kwargs for get_prompt
        kwargs = {"name": name}
        if label:
            kwargs["label"] = label
        if version is not None:
            kwargs["version"] = version
        if fallback:
            kwargs["fallback"] = fallback
        if cache_ttl_seconds:
            kwargs["cache_ttl_seconds"] = cache_ttl_seconds

        prompt = langfuse.get_prompt(**kwargs)
        logger.debug(f"Fetched Langfuse prompt: {name} (label={label}, version={version})")
        return prompt

    except Exception as e:
        logger.warning(f"Failed to fetch prompt '{name}' from Langfuse: {e}")
        return None


def compile_prompt(prompt: Any, **variables) -> Optional[str]:
    """
    Compile a Langfuse prompt with variables.

    Args:
        prompt: Langfuse prompt object from get_prompt()
        **variables: Variables to substitute in the prompt template

    Returns:
        Compiled prompt string, or None if compilation fails

    Example:
        prompt = get_prompt("sales-agent-system")
        compiled = compile_prompt(
            prompt,
            company_name="Acme Corp",
            agent_name="Alex",
            product_description="AI-powered sales assistant"
        )
    """
    if prompt is None:
        return None

    try:
        compiled = prompt.compile(**variables)
        return compiled

    except Exception as e:
        logger.warning(f"Failed to compile prompt: {e}")
        return None


def get_prompt_for_org(
    prompt_name: str,
    organization_id: str,
    org_variables: dict,
    label: str = "production",
) -> tuple[Optional[str], Optional[Any]]:
    """
    Fetch and compile a prompt for a specific organization.

    This is a convenience function that fetches a prompt template from Langfuse
    and compiles it with organization-specific variables.

    Args:
        prompt_name: The prompt name in Langfuse
        organization_id: Organization UUID for metadata tracking
        org_variables: Dict of variables to compile into the prompt
        label: Langfuse label to use (default "production")

    Returns:
        Tuple of (compiled_prompt_text, prompt_object)
        The prompt_object can be passed to trace_generation() for linking

    Example:
        compiled, prompt = get_prompt_for_org(
            "sales-agent-system",
            organization_id=str(org_uuid),
            org_variables={
                "company_name": sales_agent.company_name,
                "agent_name": sales_agent.agent_name,
                "product_description": sales_agent.product_description,
            }
        )
        if compiled:
            # Use compiled prompt
            trace_generation(..., prompt=prompt)
    """
    prompt = get_prompt(prompt_name, label=label)
    if not prompt:
        logger.debug(f"Prompt '{prompt_name}' not found in Langfuse, using fallback")
        return None, None

    compiled = compile_prompt(prompt, **org_variables)
    if not compiled:
        logger.warning(f"Failed to compile prompt '{prompt_name}' for org {organization_id}")
        return None, None

    logger.debug(
        f"Compiled prompt '{prompt_name}' for org {organization_id} "
        f"(version={getattr(prompt, 'version', 'unknown')})"
    )
    return compiled, prompt


# =============================================================================
# SALES AGENT PROMPT MANAGEMENT
# =============================================================================

ORG_PROMPT_PREFIX = "demo_agent_full_"
LEGACY_ORG_PROMPT_PREFIX = "sales_agent_full_"


def _slugify_company_name(company_name: Optional[str]) -> str:
    """Create a Langfuse-safe company slug."""
    if not company_name:
        return "unknown_company"
    slug = re.sub(r"[^a-z0-9]+", "_", company_name.strip().lower()).strip("_")
    return slug or "unknown_company"


def get_org_sales_agent_prompt_name(
    organization_id: str,
    company_name: Optional[str] = None,
) -> str:
    """
    Build a deterministic Langfuse prompt name for an organization-specific snapshot.

    Args:
        organization_id: Organization UUID string
        company_name: Optional company/org display name for readability

    Returns:
        Prompt name safe for Langfuse prompt lookup/creation.
    """
    normalized = re.sub(r"[^a-z0-9_]", "", (organization_id or "").lower().replace("-", "_"))
    if not normalized:
        normalized = "unknown"
    company_slug = _slugify_company_name(company_name)
    return f"{ORG_PROMPT_PREFIX}{company_slug}_org_{normalized}"


def get_legacy_org_sales_agent_prompt_name(
    organization_id: str,
    company_name: Optional[str] = None,
) -> str:
    """Legacy org prompt name format used before demo_agent_full rename."""
    normalized = re.sub(r"[^a-z0-9_]", "", (organization_id or "").lower().replace("-", "_"))
    if not normalized:
        normalized = "unknown"
    company_slug = _slugify_company_name(company_name)
    return f"{LEGACY_ORG_PROMPT_PREFIX}{company_slug}_org_{normalized}"


def get_org_sales_agent_prompt_name_candidates(
    organization_id: str,
    company_name: Optional[str] = None,
) -> list[str]:
    """
    Candidate org prompt names in lookup priority order.

    New prefix is preferred, legacy prefix is kept for backward compatibility.
    """
    names = [
        get_org_sales_agent_prompt_name(organization_id, company_name=company_name),
        get_legacy_org_sales_agent_prompt_name(organization_id, company_name=company_name),
    ]
    deduped: list[str] = []
    for name in names:
        if name not in deduped:
            deduped.append(name)
    return deduped


def get_compiled_org_sales_agent_prompt(
    organization_id: str,
    *,
    agent_name: str = "Hobbes",
    company_name: str = "Hobbes",
    contact_email: str = "team@hihobbes.com",
    prompt_variables: Optional[dict[str, Any]] = None,
    label: str = "production",
) -> tuple[Optional[str], Optional[Any]]:
    """
    Fetch and compile an org-specific prompt snapshot only.

    Unlike get_sales_agent_full_prompt(), this helper never falls back to the
    generic global prompt assembly path. Use it when the caller wants a quick
    org-snapshot lookup without paying the cost of fetching many global sections.
    """
    template_variables: dict[str, Any] = {
        "agent_name": agent_name,
        "company_name": company_name,
        "contact_email": contact_email,
    }
    if prompt_variables:
        template_variables.update({k: v for k, v in prompt_variables.items() if v is not None})

    for org_prompt_name in get_org_sales_agent_prompt_name_candidates(
        organization_id,
        company_name=company_name,
    ):
        org_prompt = get_prompt(org_prompt_name, label=label)
        if not org_prompt:
            continue
        try:
            return org_prompt.compile(**template_variables), org_prompt
        except Exception as e:
            logger.warning(f"Failed to compile org-specific prompt '{org_prompt_name}': {e}")

    return None, None


def is_org_sales_agent_prompt_name(prompt_name: str) -> bool:
    """Return True when prompt name matches org-scoped full prompt naming."""
    if not isinstance(prompt_name, str):
        return False
    return (
        "_org_" in prompt_name
        and (
            prompt_name.startswith(ORG_PROMPT_PREFIX)
            or prompt_name.startswith(LEGACY_ORG_PROMPT_PREFIX)
        )
    )


async def deactivate_org_sales_agent_prompt_snapshot(
    organization_id: str | UUID,
    company_names: Optional[list[str]] = None,
    label: str = "production",
) -> bool:
    """
    Deactivate org-specific prompt snapshot by removing a serving label.

    Langfuse prompt history is preserved; this only removes the active label
    so runtime fetches by label stop resolving to stale snapshots.
    """
    langfuse = _get_langfuse()
    if not langfuse:
        return False

    org_str = str(organization_id)
    prompt_names: list[str] = []

    # Try provided company-name variants first (current + org display names).
    for company_name in (company_names or []):
        for name in get_org_sales_agent_prompt_name_candidates(org_str, company_name=company_name):
            if name not in prompt_names:
                prompt_names.append(name)

    # Always include fallback deterministic names.
    for fallback_name in get_org_sales_agent_prompt_name_candidates(org_str, company_name=None):
        if fallback_name not in prompt_names:
            prompt_names.append(fallback_name)

    any_found = False
    all_ok = True

    for prompt_name in prompt_names:
        prompt = get_prompt(prompt_name, label=label, cache_ttl_seconds=0)
        if not prompt:
            continue

        any_found = True
        version = getattr(prompt, "version", None)
        if version is None:
            logger.warning(
                "Cannot deactivate prompt '%s' for org %s: missing version",
                prompt_name,
                org_str,
            )
            all_ok = False
            continue

        existing_labels = list(getattr(prompt, "labels", []) or [])
        target = label.lower()
        # Keep non-target labels while stripping serving labels.
        new_labels = [
            lbl for lbl in existing_labels
            if str(lbl).lower() not in {target, "latest"}
        ]

        try:
            if not hasattr(langfuse, "update_prompt"):
                logger.warning("Langfuse client missing update_prompt; cannot deactivate '%s'", prompt_name)
                all_ok = False
                continue

            await asyncio.to_thread(
                langfuse.update_prompt,
                name=prompt_name,
                version=version,
                new_labels=new_labels,
            )
            logger.info(
                "Deactivated org prompt snapshot '%s' by removing label '%s'",
                prompt_name,
                label,
            )
        except Exception as e:
            logger.warning("Failed to deactivate org prompt '%s': %s", prompt_name, e)
            all_ok = False

    if not any_found:
        logger.info(
            "No org-specific prompt snapshot found to deactivate for org %s (label=%s)",
            org_str,
            label,
        )
        return True

    try:
        clear_prompt_cache = getattr(langfuse, "clear_prompt_cache", None)
        if callable(clear_prompt_cache):
            clear_prompt_cache()
    except Exception:
        # Cache clear is best-effort.
        pass

    try:
        langfuse.flush()
    except Exception:
        # Flush is best-effort.
        pass

    return all_ok


async def upsert_org_sales_agent_prompt_snapshot(
    organization_id: str,
    prompt_text: str,
    company_name: Optional[str] = None,
    label: str = "production",
    created_by_user_id: Optional[str] = None,
    created_by: Optional[str] = None,
    summary: Optional[str] = None,
    full_summary: Optional[str] = None,
) -> bool:
    """
    Upsert an organization-scoped sales agent prompt snapshot in Langfuse.

    This creates a dedicated prompt name per organization and writes a new version
    each time it is called. It is intentionally best-effort.

    Args:
        organization_id: Organization UUID string
        prompt_text: Fully rendered prompt text for this organization
        company_name: Optional company/org display name for readable prompt names
        label: Prompt label to assign (default: production)

    Returns:
        True if snapshot was written, False otherwise.
    """
    langfuse = _get_langfuse()
    if not langfuse:
        return False

    prompt_name = get_org_sales_agent_prompt_name(organization_id, company_name=company_name)
    short_org = (organization_id or "").replace("-", "")[:12].lower() or "unknown"
    labels = [label, "voice-agent", "org-specific", f"org-{short_org}"]

    try:
        prompt = await asyncio.to_thread(
            langfuse.create_prompt,
            name=prompt_name,
            type="text",
            prompt=prompt_text,
            labels=labels,
            config={
                "source": "sales-agent-db-snapshot",
                "organization_id": organization_id,
                "company_name": company_name,
            },
        )
        try:
            version = getattr(prompt, "version", None)
            if version is not None:
                from services.prompt_version_metadata_service import (
                    PromptVersionMetadataService,
                )

                metadata_service = PromptVersionMetadataService()
                await metadata_service.upsert_metadata(
                    organization_id=organization_id,
                    prompt_name=prompt_name,
                    version=int(version),
                    created_by_user_id=created_by_user_id,
                    created_by=created_by,
                    summary=summary,
                    full_summary=full_summary,
                    source_type="db_snapshot",
                    context={
                        "source_type": "db_snapshot",
                        "prompt_name": prompt_name,
                        "organization_name": company_name,
                        "label": label,
                    },
                    generate_missing_summaries=False,
                )
        except Exception as metadata_error:
            logger.warning(
                "Failed to persist prompt version metadata for snapshot '%s': %s",
                prompt_name,
                metadata_error,
            )
        try:
            clear_prompt_cache = getattr(langfuse, "clear_prompt_cache", None)
            if callable(clear_prompt_cache):
                clear_prompt_cache()
        except Exception:
            # Cache clear is best-effort.
            pass
        logger.info(f"Updated org-specific Langfuse prompt '{prompt_name}' (label={label})")
        return True
    except Exception as e:
        logger.warning(f"Failed to upsert org-specific prompt '{prompt_name}': {e}")
        return False


def get_sales_agent_full_prompt(
    agent_name: str = "Hobbes",
    company_name: str = "Hobbes",
    contact_email: str = "team@hihobbes.com",
    organization_id: Optional[str] = None,
    prompt_variables: Optional[dict[str, Any]] = None,
    section_overrides: Optional[dict[str, str]] = None,
    prefer_org_prompt: bool = True,
    label: str = "production",
    fallback_to_local: bool = True,
) -> tuple[Optional[str], Optional[Any]]:
    """
    Fetch and compile the full sales agent prompt from Langfuse.

    IMPORTANT: The Python SDK does NOT support automatic composability resolution.
    This function manually fetches and concatenates all 24 section prompts.
    
    The @@@langfusePrompt:...@@@ syntax only works in the Langfuse UI Playground,
    NOT in the Python SDK's compile() method. See: https://langfuse.com/faq/all/conditional-prompt-embedding

    Args:
        agent_name: Name of the AI agent (default "Hobbes")
        company_name: Company name for branding (default "Hobbes")
        contact_email: Contact email for the company
        organization_id: Optional organization UUID for org-scoped prompt lookup
        prompt_variables: Optional extra variables to compile into prompt templates
        section_overrides: Optional per-section full-text overrides
        prefer_org_prompt: If True, tries org-specific prompt before global sections
        label: Langfuse label to use (default "production")
        fallback_to_local: If True, fall back to local prompt if Langfuse fails

    Returns:
        Tuple of (compiled_prompt_text, prompt_object)
        Returns (None, None) if Langfuse unavailable and fallback_to_local=True
    """
    # Canonical section order comes from global policy model
    section_names = get_langfuse_section_names()

    template_variables: dict[str, Any] = {
        "agent_name": agent_name,
        "company_name": company_name,
        "contact_email": contact_email,
    }
    if prompt_variables:
        template_variables.update({k: v for k, v in prompt_variables.items() if v is not None})

    try:
        # Prefer org-specific prompt snapshots when available
        if organization_id and prefer_org_prompt:
            for org_prompt_name in get_org_sales_agent_prompt_name_candidates(
                organization_id,
                company_name=company_name,
            ):
                org_prompt = get_prompt(org_prompt_name, label=label)
                if not org_prompt:
                    continue
                try:
                    compiled = org_prompt.compile(**template_variables)
                    logger.info(
                        f"Using org-specific Langfuse prompt '{org_prompt_name}' "
                        f"(label={label}, org={organization_id})"
                    )
                    return compiled, org_prompt
                except Exception as e:
                    logger.warning(f"Failed to compile org-specific prompt '{org_prompt_name}': {e}")

        sections = []
        missing_sections = []
        
        # Fetch and compile each section individually
        for section_name in section_names:
            if section_overrides and section_name in section_overrides:
                override_text = (section_overrides.get(section_name) or "").strip()
                if override_text:
                    sections.append(override_text)
                # Explicit override (including empty) suppresses default section fetch.
                continue

            prompt = get_prompt(section_name, label=label)
            if not prompt:
                missing_sections.append(section_name)
                logger.warning(f"Section prompt '{section_name}' not found in Langfuse")
                continue
            
            try:
                # Compile with template variables
                compiled = prompt.compile(**template_variables)
                sections.append(compiled)
            except Exception as e:
                logger.warning(f"Failed to compile section '{section_name}': {e}")
                missing_sections.append(section_name)
        
        # Check if we got enough sections to proceed
        if len(sections) < len(section_names) * 0.5:  # Less than 50% of sections
            logger.warning(
                f"Only {len(sections)}/{len(section_names)} sections loaded from Langfuse. "
                f"Missing: {', '.join(missing_sections[:5])}{'...' if len(missing_sections) > 5 else ''}"
            )
            if fallback_to_local:
                return None, None
            raise ValueError(f"Too many missing sections: {len(missing_sections)}/{len(section_names)}")
        
        if missing_sections:
            logger.info(f"Loaded {len(sections)}/{len(section_names)} sections (missing: {len(missing_sections)})")
        
        # Concatenate all sections
        full_prompt = "\n\n".join(sections)
        
        logger.info(
            f"Compiled full sales agent prompt from {len(sections)} Langfuse sections "
            f"({len(full_prompt)} chars, label={label})"
        )
        
        # Return the compiled prompt and None for prompt object since we don't have a single prompt
        return full_prompt, None

    except Exception as e:
        logger.warning(f"Failed to build prompt from Langfuse sections: {e}")
        if fallback_to_local:
            return None, None
        raise


def get_individual_prompt(
    prompt_name: str,
    agent_name: str = "Hobbes",
    company_name: str = "Hobbes",
    contact_email: str = "team@hihobbes.com",
    label: str = "production",
) -> tuple[Optional[str], Optional[Any]]:
    """
    Fetch and compile an individual section prompt from Langfuse.

    This can be used to fetch specific prompts like 'get_voice_conversation_rules',
    'get_base_instruction', etc. for customization or testing.

    Args:
        prompt_name: Name of the prompt in Langfuse (e.g., 'get_voice_conversation_rules')
        agent_name: Name of the AI agent
        company_name: Company name for branding
        contact_email: Contact email for the company
        label: Langfuse label to use (default "production")

    Returns:
        Tuple of (compiled_prompt_text, prompt_object)

    Example:
        compiled, prompt = get_individual_prompt(
            "get_guardrails_and_boundaries",
            company_name="Acme Corp"
        )
    """
    prompt = get_prompt(prompt_name, label=label)
    if not prompt:
        logger.debug(f"Prompt '{prompt_name}' not found in Langfuse")
        return None, None

    try:
        compiled = prompt.compile(
            agent_name=agent_name,
            company_name=company_name,
            contact_email=contact_email,
        )
        return compiled, prompt

    except Exception as e:
        logger.warning(f"Failed to compile prompt '{prompt_name}': {e}")
        return None, None


def is_langfuse_available() -> bool:
    """
    Check if Langfuse is configured and available.

    Returns:
        True if Langfuse client is initialized, False otherwise
    """
    return _get_langfuse() is not None


def test_connection() -> bool:
    """
    Test Langfuse connection by sending a test trace.

    Returns True if successful, False otherwise.
    Call this to verify your Langfuse setup is working.
    """
    langfuse = _get_langfuse()
    if not langfuse:
        logger.error("Langfuse not configured - check LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY")
        return False

    try:
        # Verify auth
        if hasattr(langfuse, 'auth_check'):
            langfuse.auth_check()

        # Create a test trace using context manager
        test_input = {"message": "Testing Langfuse connection"}
        test_output = {"status": "success"}

        with langfuse.start_as_current_observation(
            as_type="span",
            name="langfuse-connection-test",
        ) as span:
            span.update(
                input=test_input,
                output=test_output,
                metadata={"test": True},
            )

            with langfuse.start_as_current_observation(
                as_type="generation",
                name="test-generation",
                model="test",
            ) as gen:
                gen.update(
                    input=test_input,
                    output=test_output,
                )

        # Force flush to send immediately
        langfuse.flush()

        logger.info("Langfuse connection test successful! Check your Langfuse dashboard.")
        return True

    except Exception as e:
        logger.error(f"Langfuse connection test failed: {e}")
        return False


# Allow running as script to test connection
if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)

    print("Testing Langfuse connection...")
    print(f"  LANGFUSE_PUBLIC_KEY: {'set' if os.getenv('LANGFUSE_PUBLIC_KEY') else 'NOT SET'}")
    print(f"  LANGFUSE_SECRET_KEY: {'set' if os.getenv('LANGFUSE_SECRET_KEY') else 'NOT SET'}")
    print(f"  LANGFUSE_BASE_URL: {os.getenv('LANGFUSE_BASE_URL', os.getenv('LANGFUSE_HOST', 'https://cloud.langfuse.com (default)'))}")
    print()

    success = test_connection()

    if success:
        print("\n✓ Langfuse connection successful! Check your dashboard.")
        sys.exit(0)
    else:
        print("\n✗ Langfuse connection failed. Check your environment variables:")
        print("  - LANGFUSE_PUBLIC_KEY (required)")
        print("  - LANGFUSE_SECRET_KEY (required)")
        print("  - LANGFUSE_BASE_URL (optional, defaults to https://cloud.langfuse.com)")
        sys.exit(1)
