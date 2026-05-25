"""
Trace Fetcher Service.

Fetches traces and evaluator scores from Langfuse for analysis.
Supports date-range filtering and dynamic evaluator discovery.

Uses the Langfuse SDK typed API clients (langfuse.api) instead of
raw HTTP calls.  Access pattern:
    lf = Langfuse(...)
    lf.api.trace.list(...)        # sync
    lf.api.scores.get_many(...)   # sync
"""

import asyncio
import os
import logging
import random
from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional

from langfuse import Langfuse

from prompt_optimizer.schemas.models import (
    EvaluatorScore,
    LowScoreTrace,
    TraceFetchResult,
    EvaluatorStats,
)

logger = logging.getLogger(__name__)

# Per-request timeout for Langfuse API calls (seconds)
_API_TIMEOUT = 120

# Default caps for smart trace selection
_DEFAULT_MAX_TRACES_PER_DAY = 50
_DEFAULT_MIN_SESSION_TURNS = 3


class TraceFetcher:
    """
    Fetches traces and scores from Langfuse.
    
    Features:
    - Fetch traces within a date range
    - Get all evaluator scores for traces
    - Filter traces below score threshold
    - Dynamically discover all active evaluators
    - Normalize scores to 0-1 scale
    
    Uses the Langfuse SDK typed API clients exclusively.
    """
    
    def __init__(
        self,
        secret_key: Optional[str] = None,
        public_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        """
        Initialize the trace fetcher.
        
        Args:
            secret_key: Langfuse secret key (defaults to LANGFUSE_SECRET_KEY env var)
            public_key: Langfuse public key (defaults to LANGFUSE_PUBLIC_KEY env var)
            base_url: Langfuse base URL (defaults to LANGFUSE_BASE_URL env var)
        """
        self.secret_key = (secret_key or os.getenv("LANGFUSE_SECRET_KEY") or "").strip()
        self.public_key = (public_key or os.getenv("LANGFUSE_PUBLIC_KEY") or "").strip()
        self.base_url = (
            base_url 
            or os.getenv("LANGFUSE_BASE_URL") 
            or os.getenv("LANGFUSE_HOST") 
            or "https://cloud.langfuse.com"
        ).strip().rstrip("/")
        
        if not self.secret_key or not self.public_key:
            logger.warning("Langfuse credentials not configured")
        
        # Initialize Langfuse SDK client lazily so env changes in tests still apply.
        self._langfuse: Optional[Langfuse] = None
    
    @property
    def langfuse(self) -> Optional[Langfuse]:
        """Lazy-init the Langfuse client."""
        if self._langfuse is None and self.secret_key and self.public_key:
            self._langfuse = Langfuse(
                secret_key=self.secret_key,
                public_key=self.public_key,
                host=self.base_url,
                timeout=120,
            )
        return self._langfuse
    
    def _normalize_score(self, score: float) -> float:
        """
        Normalize score to 0-1 range.
        
        Handles both 0-1 and 0-100 scales.
        """
        if score is None:
            return 0.0
        
        # If score > 1, assume it's on 0-100 scale
        if score > 1:
            return min(score / 100.0, 1.0)
        
        return max(0.0, min(score, 1.0))
    
    async def get_all_evaluators(self) -> list[dict]:
        """
        Get all active evaluators from Langfuse.
        
        Uses the Langfuse SDK score listing API to paginate
        through scores and discover unique evaluator names.
        
        Returns:
            List of evaluator configs with name, description, etc.
        """
        if not self.langfuse:
            return []
        
        try:
            evaluators: dict[str, dict] = {}
            page = 1
            max_pages = 100
            pages_without_new_evaluators = 0
            max_stale_pages = 10
            
            while page <= max_pages:
                response = await asyncio.to_thread(
                    self.langfuse.api.scores.get_many,
                    limit=100,
                    page=page,
                    request_options={"timeout_in_seconds": _API_TIMEOUT},
                )
                
                scores = response.data or []
                prev_count = len(evaluators)
                
                for score in scores:
                    name = score.name
                    if name and name not in evaluators:
                        evaluators[name] = {
                            "name": name,
                            "source": getattr(score, "source", None),
                            "data_type": getattr(score, "data_type", None),
                        }
                
                if len(evaluators) > prev_count:
                    pages_without_new_evaluators = 0
                else:
                    pages_without_new_evaluators += 1
                
                if len(scores) < 100:
                    break
                
                if pages_without_new_evaluators >= max_stale_pages:
                    logger.info(f"Stopping early - no new evaluators for {max_stale_pages} pages")
                    break
                
                page += 1
            
            logger.info(f"Discovered {len(evaluators)} evaluators from Langfuse (fetched {page} pages)")
            return list(evaluators.values())
            
        except Exception as e:
            logger.error(f"Failed to fetch evaluators: {e}")
            return []
    
    # Trace names that correspond to real conversations/runs.
    # Used for server-side filtering to skip Langfuse's own evaluator traces.
    _TRACE_NAME_ALLOWLIST = [
        "experiment-item-run",
        "pipecat-voice-call",
        "voice-conversation",
    ]

    # ── Smart trace selection helpers ──────────────────────────────────

    @staticmethod
    def _count_session_turns(trace: dict) -> int:
        """Estimate the number of conversation turns from a trace.

        Checks (in priority order):
        1. metadata.turn_count (if the agent explicitly recorded it)
        2. Length of output when it looks like a message list
        3. Rough heuristic: count speaker-change markers in the transcript
        """
        metadata = trace.get("metadata") or {}
        if isinstance(metadata, dict):
            tc = metadata.get("turn_count")
            if tc is not None:
                try:
                    return int(tc)
                except (ValueError, TypeError):
                    pass

        output = trace.get("output")
        if isinstance(output, list):
            return len(output)

        # Heuristic: count lines that look like speaker turns
        text = ""
        if isinstance(output, str):
            text = output
        elif isinstance(output, dict):
            text = output.get("transcript_text", "") or ""

        if not text:
            return 0

        turn_markers = 0
        for line in text.splitlines():
            stripped = line.strip()
            if stripped and (stripped.startswith(("User:", "Assistant:", "Human:", "AI:", "Agent:", "Customer:", "Visitor:"))):
                turn_markers += 1
        return max(turn_markers, 1) if text.strip() else 0

    @staticmethod
    def _trace_has_error(trace: dict) -> bool:
        """Return True if the trace looks like it ended in an error."""
        metadata = trace.get("metadata") or {}
        if isinstance(metadata, dict):
            if metadata.get("error") or metadata.get("has_error"):
                return True
            status = str(metadata.get("status", "")).lower()
            if status in ("error", "failed", "crashed"):
                return True

        tags = trace.get("tags") or []
        if any("error" in str(t).lower() for t in tags):
            return True

        return False

    @staticmethod
    def stratified_sample(
        traces: list[dict],
        limit: int,
        max_per_day: int = _DEFAULT_MAX_TRACES_PER_DAY,
    ) -> list[dict]:
        """Sample *limit* traces spread evenly across calendar days.

        For each day in the time window, up to *max_per_day* traces are
        kept (randomly sampled when a day exceeds the cap).  Then traces
        are distributed round-robin across days until *limit* is reached.
        """
        if len(traces) <= limit and len(traces) <= max_per_day:
            return traces

        # Bucket by date
        buckets: dict[str, list[dict]] = defaultdict(list)
        for t in traces:
            raw = t.get("createdAt", "")
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                day_key = dt.strftime("%Y-%m-%d")
            except (ValueError, TypeError):
                day_key = "unknown"
            buckets[day_key].append(t)

        # Cap each day and shuffle
        for day_key in buckets:
            day_traces = buckets[day_key]
            if len(day_traces) > max_per_day:
                buckets[day_key] = random.sample(day_traces, max_per_day)
            else:
                random.shuffle(day_traces)

        # Round-robin across days
        sorted_days = sorted(buckets.keys())
        result: list[dict] = []
        day_iterators = {d: iter(buckets[d]) for d in sorted_days}

        while len(result) < limit and day_iterators:
            exhausted: list[str] = []
            for d in sorted_days:
                if d not in day_iterators:
                    continue
                try:
                    result.append(next(day_iterators[d]))
                    if len(result) >= limit:
                        break
                except StopIteration:
                    exhausted.append(d)
            for d in exhausted:
                del day_iterators[d]

        return result

    def apply_smart_filters(
        self,
        traces: list[dict],
        *,
        min_session_turns: int = 0,
        exclude_errored: bool = False,
        max_traces_per_day: int = 0,
        limit: int = 0,
    ) -> list[dict]:
        """Apply smart trace selection filters.

        Args:
            traces: Raw traces from Langfuse.
            min_session_turns: Drop traces with fewer turns (0 = disabled).
            exclude_errored: Drop traces that ended in errors.
            max_traces_per_day: Per-day cap for stratified sampling (0 = disabled).
            limit: Final trace count limit after stratified sampling (0 = no limit).

        Returns:
            Filtered and optionally stratified-sampled traces.
        """
        pre = len(traces)

        if exclude_errored:
            traces = [t for t in traces if not self._trace_has_error(t)]
            if len(traces) < pre:
                logger.info(
                    "Smart filter: excluded %d errored traces (%d -> %d)",
                    pre - len(traces), pre, len(traces),
                )

        if min_session_turns > 0:
            pre2 = len(traces)
            traces = [
                t for t in traces
                if self._count_session_turns(t) >= min_session_turns
            ]
            if len(traces) < pre2:
                logger.info(
                    "Smart filter: excluded %d short traces (<%d turns, %d -> %d)",
                    pre2 - len(traces), min_session_turns, pre2, len(traces),
                )

        if max_traces_per_day > 0 or limit > 0:
            effective_limit = limit if limit > 0 else len(traces)
            effective_per_day = max_traces_per_day if max_traces_per_day > 0 else effective_limit
            pre3 = len(traces)
            traces = self.stratified_sample(traces, effective_limit, effective_per_day)
            if len(traces) < pre3:
                logger.info(
                    "Smart filter: stratified sample %d -> %d (limit=%d, per_day=%d)",
                    pre3, len(traces), effective_limit, effective_per_day,
                )

        return traces

    async def fetch_traces(
        self,
        since_date: datetime,
        until_date: Optional[datetime] = None,
        organization_id: Optional[str] = None,
        company_name: Optional[str] = None,
        prompt_name: Optional[str] = None,  # Deprecated: use organization_id instead
        limit: int = 100,
        tags: Optional[list[str]] = None,
        exclude_trace_ids: Optional[set[str]] = None,
        trace_name_allowlist: Optional[list[str]] = None,
        order_by: str = "timestamp.asc",
        # Smart selection params
        min_session_turns: int = 0,
        exclude_errored: bool = False,
        max_traces_per_day: int = 0,
        # Source attribution
        source_filter: str = "all",
        batch_id: Optional[str] = None,
    ) -> list[dict]:
        """
        Fetch traces from Langfuse within a date range.

        Uses the Langfuse typed API client (trace.list) with server-side
        filtering via the ``filter`` JSON parameter for organization_id
        and trace name allow-listing.

        Args:
            since_date: Start date for trace fetch
            until_date: End date (defaults to now)
            organization_id: Filter by organization_id in trace metadata (server-side)
            company_name: Filter by company_name in trace metadata (client-side fallback)
            prompt_name: DEPRECATED - Optional filter by prompt name in metadata
            limit: Maximum traces to fetch
            tags: Optional list of tags for server-side filtering
            exclude_trace_ids: Optional set of trace IDs to skip (already processed)
            trace_name_allowlist: Trace names to include (server-side). Defaults to
                ``_TRACE_NAME_ALLOWLIST`` when *organization_id* is provided.
            order_by: Server-side sort order (default ``timestamp.asc`` — oldest first
                for correct CDC watermark advancement). Format: ``field.asc`` or
                ``field.desc``.
            source_filter: ``"real"`` keeps only customer-traffic traces (those
                without a ``batch_id`` in metadata); ``"simulated"`` keeps only
                eval-batch traces (those with a ``batch_id`` matching the
                ``batch_id`` arg); ``"all"`` (default) preserves the legacy
                behaviour of returning both. Applied client-side because the
                Langfuse JSON filter syntax cannot natively express
                ``metadata.batch_id IS NULL``.
            batch_id: When ``source_filter="simulated"``, restricts traces to
                this batch only (server-side metadata filter). Required when
                ``source_filter="simulated"``; ignored otherwise.

        Returns:
            List of trace dictionaries ordered oldest-first by default.
        """
        # Validate source_filter early so misuse fails loudly rather than
        # silently returning the wrong slice of traces.
        if source_filter not in ("all", "real", "simulated"):
            raise ValueError(
                f"Unsupported source_filter {source_filter!r}; "
                "expected 'all', 'real', or 'simulated'"
            )
        if source_filter == "simulated" and not batch_id:
            raise ValueError(
                "batch_id is required when source_filter='simulated'"
            )
        if not self.langfuse:
            return []
        
        if until_date is None:
            until_date = datetime.now(timezone.utc)
        
        # Ensure timezone-aware
        if since_date.tzinfo is None:
            since_date = since_date.replace(tzinfo=timezone.utc)
        if until_date.tzinfo is None:
            until_date = until_date.replace(tzinfo=timezone.utc)
        
        try:
            all_traces: list[dict] = []
            page = 1
            excluded_ids = set(exclude_trace_ids or [])

            # ── Build server-side filter JSON ──
            import json as _json

            filter_conditions: list[dict] = []

            # Server-side: organization_id in metadata
            if organization_id:
                filter_conditions.append({
                    "type": "stringObject",
                    "column": "metadata",
                    "key": "organization_id",
                    "operator": "=",
                    "value": organization_id,
                })

            # Server-side: restrict to known conversation trace names
            names = trace_name_allowlist if trace_name_allowlist is not None else (
                self._TRACE_NAME_ALLOWLIST if organization_id else None
            )
            if names:
                filter_conditions.append({
                    "type": "stringOptions",
                    "column": "name",
                    "operator": "any of",
                    "value": names,
                })

            # Server-side: pin to a specific simulation batch when requested.
            # The ``run_experiment`` calls in batch_eval_service.py attach
            # ``batch_id`` to each trace's metadata, so an equality filter is
            # exact and avoids paging through unrelated traces.
            if source_filter == "simulated" and batch_id:
                filter_conditions.append({
                    "type": "stringObject",
                    "column": "metadata",
                    "key": "batch_id",
                    "operator": "=",
                    "value": batch_id,
                })

            filter_json = _json.dumps(filter_conditions) if filter_conditions else None

            # Client-side filtering only needed for company_name/prompt_name (legacy)
            _needs_client_filter = bool(company_name or prompt_name) and not organization_id

            logger.info(
                "fetch_traces: org=%s, since=%s, until=%s, limit=%d, "
                "server_filters=%d, name_allowlist=%s",
                organization_id,
                since_date.isoformat(),
                until_date.isoformat(),
                limit,
                len(filter_conditions),
                names,
            )

            while len(all_traces) < limit:
                list_kwargs: dict = {
                    "page": page,
                    "limit": min(limit, 100),
                    "from_timestamp": since_date,
                    "to_timestamp": until_date,
                    "order_by": order_by,
                    "request_options": {"timeout_in_seconds": _API_TIMEOUT},
                }
                if tags:
                    list_kwargs["tags"] = tags
                if filter_json:
                    list_kwargs["filter"] = filter_json

                response = await asyncio.to_thread(
                    self.langfuse.api.trace.list,
                    **list_kwargs,
                )
                
                traces = response.data or []
                if not traces:
                    break
                
                # Convert SDK objects to dicts
                filtered_traces: list[dict] = []
                for trace in traces:
                    metadata = getattr(trace, "metadata", None) or {}
                    trace_tags = getattr(trace, "tags", None) or []
                    
                    trace_dict = {
                        "id": trace.id,
                        "name": getattr(trace, "name", None),
                        "input": getattr(trace, "input", None),
                        "output": getattr(trace, "output", None),
                        "metadata": metadata,
                        "tags": trace_tags,
                        "createdAt": str(getattr(trace, "timestamp", "")),
                    }

                    if trace_dict["id"] in excluded_ids:
                        continue

                    # When server-side filters handle org_id, no client-side needed
                    if not _needs_client_filter:
                        filtered_traces.append(trace_dict)
                        continue

                    # Legacy client-side filters (company_name / prompt_name)
                    if company_name:
                        trace_company = metadata.get("company_name") if isinstance(metadata, dict) else None
                        if trace_company and trace_company.lower() == company_name.lower():
                            filtered_traces.append(trace_dict)
                            continue
                    
                    if prompt_name:
                        if (prompt_name in str(metadata) or 
                            prompt_name in str(trace_tags)):
                            filtered_traces.append(trace_dict)
                            continue
                
                all_traces.extend(filtered_traces)
                
                # Check if we got fewer than page size - no more pages
                if len(traces) < min(limit, 100):
                    break
                
                page += 1
                if page > 100:  # Safety limit
                    logger.warning(f"Reached max page limit ({page} pages)")
                    break
            
            logger.info(
                "Fetched %s traces from Langfuse (in %s page(s), excluded=%s)",
                len(all_traces),
                page,
                len(excluded_ids),
            )
            raw_traces = all_traces[:limit]

            # Client-side source filtering. Langfuse's filter syntax can't
            # express "metadata.batch_id IS NULL" directly, so the ``real``
            # case is enforced here. The ``simulated`` case is already
            # narrowed server-side via the metadata.batch_id equality filter
            # above; this client-side block is a defence-in-depth check.
            if source_filter in ("real", "simulated"):
                pre_filter = len(raw_traces)
                if source_filter == "real":
                    raw_traces = [
                        t for t in raw_traces
                        if not (
                            isinstance(t.get("metadata"), dict)
                            and t["metadata"].get("batch_id")
                        )
                    ]
                else:  # "simulated"
                    raw_traces = [
                        t for t in raw_traces
                        if (
                            isinstance(t.get("metadata"), dict)
                            and t["metadata"].get("batch_id") == batch_id
                        )
                    ]
                if len(raw_traces) < pre_filter:
                    logger.info(
                        "source_filter=%s: %d -> %d traces (batch_id=%s)",
                        source_filter, pre_filter, len(raw_traces), batch_id,
                    )

            # Apply smart trace selection filters when requested
            if min_session_turns > 0 or exclude_errored or max_traces_per_day > 0:
                raw_traces = self.apply_smart_filters(
                    raw_traces,
                    min_session_turns=min_session_turns,
                    exclude_errored=exclude_errored,
                    max_traces_per_day=max_traces_per_day,
                    limit=limit,
                )

            return raw_traces
            
        except Exception as e:
            logger.error(f"Failed to fetch traces: {e}")
            return []
    
    async def get_scores_for_trace(self, trace_id: str) -> list[EvaluatorScore]:
        """
        Get all evaluator scores for a specific trace.
        
        Uses the Langfuse SDK score listing API with a trace_id filter.
        
        Args:
            trace_id: The Langfuse trace ID
            
        Returns:
            List of EvaluatorScore objects
        """
        if not self.langfuse:
            return []
        
        scores = []
        page = 1
        page_size = 100
        
        try:
            while True:
                response = await asyncio.to_thread(
                    self.langfuse.api.scores.get_many,
                    trace_id=trace_id,
                    page=page,
                    limit=page_size,
                    request_options={"timeout_in_seconds": _API_TIMEOUT},
                )

                page_scores = response.data or []
                if not page_scores:
                    break

                for score in page_scores:
                    raw_value = getattr(score, "value", None)
                    if raw_value is not None:
                        # Ignore categorical / boolean markers (e.g. DB->Langfuse classification tags).
                        numeric_value: Optional[float]
                        if isinstance(raw_value, (int, float)):
                            numeric_value = float(raw_value)
                        elif isinstance(raw_value, str):
                            try:
                                numeric_value = float(raw_value)
                            except ValueError:
                                numeric_value = None
                        else:
                            numeric_value = None

                        if numeric_value is None:
                            continue

                        scores.append(EvaluatorScore(
                            evaluator_name=getattr(score, "name", "unknown"),
                            score=self._normalize_score(numeric_value),
                            raw_score=numeric_value,
                            reasoning=getattr(score, "comment", None),
                            source=getattr(score, "source", None),
                            created_at=self._parse_datetime(
                                str(getattr(score, "created_at", ""))
                            ),
                        ))

                if len(page_scores) < page_size:
                    break
                page += 1
            
        except Exception as e:
            logger.debug(f"Failed to get scores for trace {trace_id[:8]}...: {e}")
        
        return scores
    
    def _parse_datetime(self, dt_str: Optional[str]) -> Optional[datetime]:
        """Parse ISO datetime string."""
        if not dt_str:
            return None
        try:
            return datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
        except Exception:
            return None
    
    async def fetch_traces_with_scores(
        self,
        organization_id: str,
        prompt_name: str,
        since_date: datetime,
        until_date: Optional[datetime] = None,
        score_threshold: float = 0.6,
        evaluators_to_include: Optional[list[str]] = None,
        evaluators_to_exclude: Optional[list[str]] = None,
        limit: int = 100,
        company_name: Optional[str] = None,
        tags: Optional[list[str]] = None,
        trace_quality_filter: Optional[list[str]] = None,
        exclude_trace_ids: Optional[set[str]] = None,
        preflight_callback=None,
        # Smart selection params
        min_session_turns: int = 0,
        exclude_errored: bool = False,
        max_traces_per_day: int = 0,
    ) -> TraceFetchResult:
        """
        Fetch traces with scores and filter for low-scoring ones.
        
        Args:
            organization_id: Organization UUID (primary filter)
            prompt_name: Prompt name for result context (not used for filtering)
            since_date: Start date for trace fetch
            until_date: End date (defaults to now)
            score_threshold: Score below which traces are considered low (0-1)
            evaluators_to_include: Only analyze these evaluators (None = all)
            evaluators_to_exclude: Exclude these evaluators from analysis
            limit: Maximum traces to fetch
            company_name: Company name for fallback filtering if org_id not in metadata
            tags: Optional list of tags for server-side filtering (e.g. ["qualification:qualified"]).
                Multi-tier quality filters should not be passed here because Langfuse tag
                filtering behaves like an AND across tags. Use trace_quality_filter instead.
            trace_quality_filter: Optional quality tiers to include (e.g. ["golden", "silver"]).
                Applied client-side as an OR match against trace tags.
            exclude_trace_ids: Optional set of trace IDs to skip (already processed)
            preflight_callback: Optional async callback invoked after scores are
                fetched but *before* low-score filtering.  Signature::

                    async def callback(
                        traces: list[dict],
                        scores_by_trace: dict[str, list[EvaluatorScore]],
                    ) -> None

                The callback may mutate *scores_by_trace* in place (e.g. to
                trigger batch scoring for traces missing custom evaluations and
                then re-fetch their scores).
            
        Returns:
            TraceFetchResult with all analysis data
        """
        if until_date is None:
            until_date = datetime.now(timezone.utc)
        
        result = TraceFetchResult(
            organization_id=organization_id,
            prompt_name=prompt_name,
            since_date=since_date,
            until_date=until_date,
        )
        
        try:
            # Fetch traces - now using organization_id and company_name for filtering
            traces = await self.fetch_traces(
                since_date=since_date,
                until_date=until_date,
                organization_id=organization_id,
                company_name=company_name,
                limit=limit,
                tags=tags,
                exclude_trace_ids=exclude_trace_ids,
                min_session_turns=min_session_turns,
                exclude_errored=exclude_errored,
                max_traces_per_day=max_traces_per_day,
            )

            if trace_quality_filter:
                allowed_quality_tags = {
                    f"trace_quality:{tier}" for tier in trace_quality_filter
                }
                pre_filter_count = len(traces)
                traces = [
                    trace
                    for trace in traces
                    if allowed_quality_tags.intersection(set(trace.get("tags") or []))
                ]
                logger.info(
                    "Applied client-side trace quality OR filter %s: %s -> %s traces",
                    sorted(allowed_quality_tags),
                    pre_filter_count,
                    len(traces),
                )
            
            result.total_traces = len(traces)
            
            if not traces:
                logger.info("No traces found in the specified date range")
                return result
            
            # Get scores for each trace - using parallel async fetching
            evaluator_scores: dict[str, list[float]] = {}
            low_score_traces: list[LowScoreTrace] = []
            
            # Collect trace IDs for batch processing
            trace_ids = [t.get("id") for t in traces if t.get("id")]
            
            # Fetch scores using a semaphore sliding window.
            # Concurrency=15 benchmarked as optimal (1.7-2.5x faster than
            # the old chunked batch_size=10 approach at 25-50+ traces).
            _SCORE_FETCH_CONCURRENCY = 15
            sem = asyncio.Semaphore(_SCORE_FETCH_CONCURRENCY)

            async def _fetch_with_sem(tid: str) -> list[EvaluatorScore]:
                async with sem:
                    return await self.get_scores_for_trace(tid)

            raw_results = await asyncio.gather(
                *[_fetch_with_sem(tid) for tid in trace_ids],
                return_exceptions=True,
            )

            # Build scores_by_trace dict for all traces before filtering
            scores_by_trace: dict[str, list[EvaluatorScore]] = {}
            for idx, tid in enumerate(trace_ids):
                if idx < len(raw_results):
                    r = raw_results[idx]
                    if isinstance(r, Exception):
                        logger.debug(f"Error fetching scores: {r}")
                        scores_by_trace[tid] = []
                    else:
                        scores_by_trace[tid] = r
                else:
                    scores_by_trace[tid] = []

            # Invoke preflight callback (e.g. custom eval batch scoring) BEFORE filtering.
            # The callback may mutate scores_by_trace in place.
            if preflight_callback is not None:
                try:
                    await preflight_callback(traces, scores_by_trace)
                except Exception as cb_exc:
                    logger.warning("preflight_callback failed (non-fatal): %s", cb_exc)

            # Process scores for each trace
            for trace in traces:
                trace_id = trace.get("id")
                if not trace_id:
                    continue
                
                scores = scores_by_trace.get(trace_id, [])
                if not scores:
                    continue
                
                result.traces_with_scores += 1
                result.processed_trace_ids.append(trace_id)
                
                # Filter evaluators if specified
                if evaluators_to_include:
                    scores = [s for s in scores if s.evaluator_name in evaluators_to_include]
                if evaluators_to_exclude:
                    scores = [s for s in scores if s.evaluator_name not in evaluators_to_exclude]
                
                # Track evaluator stats
                for score in scores:
                    if score.evaluator_name not in evaluator_scores:
                        evaluator_scores[score.evaluator_name] = []
                    evaluator_scores[score.evaluator_name].append(score.score)
                
                # Check for low scores
                low_scores = [s for s in scores if s.score < score_threshold]
                if low_scores:
                    # Convert output to string if it's a dict
                    output_val = trace.get("output")
                    if isinstance(output_val, dict):
                        import json
                        output_str = json.dumps(output_val, indent=2)
                    elif output_val is not None:
                        output_str = str(output_val)
                    else:
                        output_str = None
                    
                    low_score_traces.append(LowScoreTrace(
                        trace_id=trace_id,
                        low_score_evaluators=low_scores,
                        all_scores=scores,
                        transcript=output_str,
                        input_data=trace.get("input"),
                        output_data=output_str,
                        created_at=self._parse_datetime(trace.get("createdAt")),
                    ))
            
            # Compute evaluator stats
            result.evaluators_found = list(evaluator_scores.keys())
            for evaluator_name, score_list in evaluator_scores.items():
                if score_list:
                    below_threshold = sum(1 for s in score_list if s < score_threshold)
                    result.evaluator_stats[evaluator_name] = EvaluatorStats(
                        count=len(score_list),
                        avg=sum(score_list) / len(score_list),
                        min=min(score_list),
                        max=max(score_list),
                        below_threshold=below_threshold,
                        below_threshold_pct=(below_threshold / len(score_list)) * 100,
                    )
            
            result.low_score_traces = low_score_traces

            # Compute max trace timestamp for watermark advancement
            trace_timestamps: list[datetime] = []
            for t in traces:
                dt = self._parse_datetime(t.get("createdAt"))
                if dt:
                    trace_timestamps.append(dt)
            if trace_timestamps:
                result.max_trace_timestamp = max(trace_timestamps)
            
            logger.info(
                f"Found {len(low_score_traces)} traces with low scores "
                f"out of {result.traces_with_scores} traces with scores "
                f"({result.total_traces} total traces)"
            )
            
        except Exception as e:
            logger.error(f"Error fetching traces with scores: {e}")
            result.error = str(e)
        
        return result
