"""
LangFuse Evaluator Service.

Provides functions to interact with LangFuse for:
- Listing and fetching datasets
- Listing prompts and evaluators
- Running experiments with the SDK experiment runner
- Fetching experiment results

Uses the Langfuse Python SDK — no raw HTTP / httpx calls.
All API access goes through the typed client at ``langfuse.api.*``.
"""

import logging
import os
from typing import Any, Optional
from datetime import datetime
import time
import random

logger = logging.getLogger(__name__)


def _first_present_attr(obj: Any, names: tuple[str, ...]) -> Any:
    for name in names:
        value = getattr(obj, name, None)
        if value is not None:
            return value
    return None


def _poll_item_key(item: dict) -> str | None:
    return (
        item.get("trace_id")
        or item.get("dataset_item_id")
        or item.get("langfuse_item_id")
        or item.get("observation_id")
        or item.get("id")
    )


def _score_key(score: dict) -> str:
    return (
        str(score.get("id"))
        if score.get("id") is not None
        else f"{score.get('name')}::{score.get('observation_id')}::{score.get('source')}"
    )


def _merge_score_lists(previous_scores: list[dict], current_scores: list[dict]) -> list[dict]:
    if not previous_scores:
        return list(current_scores)
    if not current_scores:
        return list(previous_scores)

    merged: list[dict] = []
    seen: set[str] = set()

    for score in current_scores:
        key = _score_key(score)
        merged.append(score)
        seen.add(key)

    for score in previous_scores:
        key = _score_key(score)
        if key in seen:
            continue
        merged.append(score)
        seen.add(key)

    return merged


def _merge_polled_items(previous_items: list[dict], current_items: list[dict]) -> list[dict]:
    if not previous_items:
        return current_items
    if not current_items:
        return previous_items

    previous_by_key = {
        key: item for item in previous_items if (key := _poll_item_key(item))
    }
    merged_items: list[dict] = []
    seen_keys: set[str] = set()

    for item in current_items:
        key = _poll_item_key(item)
        previous_item = previous_by_key.get(key) if key else None
        merged_item = dict(previous_item or {})
        merged_item.update(item)
        merged_item["scores"] = _merge_score_lists(
            (previous_item or {}).get("scores", []) or [],
            item.get("scores", []) or [],
        )
        merged_items.append(merged_item)
        if key:
            seen_keys.add(key)

    for previous_item in previous_items:
        key = _poll_item_key(previous_item)
        if key and key in seen_keys:
            continue
        merged_items.append(previous_item)

    return merged_items


def _is_transient_langfuse_error(exc: Exception) -> bool:
    text = str(exc or "").lower()
    transient_markers = (
        "timeout",
        "timed out",
        "read operation timed out",
        "temporarily",
        "connection",
        "503",
        "unavailable",
        "429",
    )
    return any(marker in text for marker in transient_markers)


def _call_langfuse_with_retry(
    operation_name: str,
    call_fn,
    *args,
    max_retries: int = 3,
    base_delay: float = 0.8,
    **kwargs,
):
    """Run a Langfuse SDK call with retries for transient network/service errors."""
    last_error: Exception | None = None
    for attempt in range(max_retries):
        try:
            return call_fn(*args, **kwargs)
        except Exception as exc:
            last_error = exc
            should_retry = attempt < max_retries - 1 and _is_transient_langfuse_error(exc)
            if not should_retry:
                raise
            delay = base_delay * (2 ** attempt) + random.uniform(0, 0.4)
            logger.warning(
                "%s failed (attempt %s/%s): %s. Retrying in %.1fs...",
                operation_name,
                attempt + 1,
                max_retries,
                exc,
                delay,
            )
            time.sleep(delay)

    raise RuntimeError(str(last_error or "unknown langfuse call failure"))


def _get_trace_scores_response(client: Any, trace_id: str):
    api = getattr(client, "api", None)
    if api is None:
        raise AttributeError("Langfuse client has no api attribute")

    scores = getattr(api, "scores", None)
    if scores is not None and hasattr(scores, "get_many"):
        return _call_langfuse_with_retry(
            f"scores.get_many(trace_id={trace_id[:8]}...)",
            scores.get_many,
            trace_id=trace_id,
        )

    raise AttributeError("Langfuse API exposes no scores.get_many client")


def _get_langfuse_client():
    """Get or initialize the Langfuse client."""
    try:
        from langfuse import Langfuse
        
        secret_key = (os.getenv("LANGFUSE_SECRET_KEY") or "").strip()
        public_key = (os.getenv("LANGFUSE_PUBLIC_KEY") or "").strip()
        base_url = (
            os.getenv("LANGFUSE_BASE_URL") 
            or os.getenv("LANGFUSE_HOST") 
            or "https://cloud.langfuse.com"
        ).strip()
        
        if not secret_key or not public_key:
            logger.warning("LangFuse credentials not configured")
            return None
            
        return Langfuse(
            secret_key=secret_key,
            public_key=public_key,
            host=base_url,
        )
    except Exception as e:
        logger.error(f"Failed to initialize Langfuse client: {e}")
        return None


def _fetch_recent_scores(limit: int = 10) -> list[dict]:
    """Fetch recent scores from LangFuse (for debugging evaluator status).
    
    Uses the Langfuse SDK score listing API.
    """
    client = _get_langfuse_client()
    if not client:
        return []
    
    try:
        response = client.api.scores.get_many(limit=limit)
        results = []
        for score in (response.data or []):
            results.append({
                "id": getattr(score, "id", None),
                "name": getattr(score, "name", None),
                "value": getattr(score, "value", None),
                "trace_id": getattr(score, "trace_id", None),
                "source": getattr(score, "source", None),
                "created_at": str(getattr(score, "created_at", "")),
            })
        return results
    except Exception as e:
        logger.debug(f"Failed to fetch recent scores: {e}")
        return []


def _get_score_config_ids() -> list[str]:
    raw = (os.getenv("EVAL_LANGFUSE_SCORE_CONFIG_IDS") or "").strip()
    if not raw:
        return []
    return [value.strip() for value in raw.split(",") if value.strip()]


def list_datasets() -> list[dict[str, Any]]:
    """
    List all available datasets from LangFuse.
    
    Uses the Langfuse typed API client (datasets.list).
    
    Returns:
        List of dataset info dicts with keys: name, description, metadata, item_count
    """
    client = _get_langfuse_client()
    if not client:
        logger.warning("LangFuse credentials not configured")
        return []
    
    try:
        response = client.api.datasets.list()
        
        datasets = []
        for dataset in (response.data or []):
            item_count = _first_present_attr(
                dataset,
                ("item_count", "items_count", "count"),
            )
            datasets.append({
                "id": getattr(dataset, "id", None),
                "name": getattr(dataset, "name", None),
                "description": getattr(dataset, "description", None),
                "metadata": getattr(dataset, "metadata", {}),
                "created_at": str(getattr(dataset, "created_at", "")),
                "item_count": item_count,
            })
        
        logger.info(f"Found {len(datasets)} datasets in LangFuse")
        return datasets
        
    except Exception as e:
        logger.error(f"Failed to list datasets: {e}")
        return []


def get_dataset(name: str) -> Optional[Any]:
    """
    Fetch a specific dataset with its items.
    
    Args:
        name: Dataset name
        
    Returns:
        Dataset object with items, or None if not found
    """
    client = _get_langfuse_client()
    if not client:
        return None
    
    try:
        dataset = client.get_dataset(name)
        logger.info(f"Fetched dataset '{name}' with {len(dataset.items)} items")
        return dataset
        
    except Exception as e:
        logger.error(f"Failed to fetch dataset '{name}': {e}")
        return None


def list_prompts() -> list[dict[str, Any]]:
    """
    List all available prompts from LangFuse.
    
    Uses the Langfuse typed API client (prompts.list).
    
    Returns:
        List of prompt info dicts with keys: name, type, labels, versions
    """
    client = _get_langfuse_client()
    if not client:
        logger.warning("LangFuse credentials not configured")
        return []
    
    try:
        response = client.api.prompts.list()
        
        prompts = []
        for prompt in (response.data or []):
            prompts.append({
                "name": getattr(prompt, "name", None),
                "type": getattr(prompt, "type", "text"),
                "labels": getattr(prompt, "labels", []),
                "created_at": str(getattr(prompt, "last_updated_at", "")),
            })
        
        logger.info(f"Found {len(prompts)} prompts in LangFuse")
        return prompts
        
    except Exception as e:
        logger.error(f"Failed to list prompts: {e}")
        return []


def get_evaluator_prompts() -> list[dict[str, Any]]:
    """
    Get prompts that are configured as evaluators in LangFuse.
    
    Evaluator prompts are identified by having 'evaluator' or 'eval' in their name,
    or by having specific labels like 'evaluator'.
    
    Returns:
        List of evaluator prompt info dicts
    """
    all_prompts = list_prompts()
    
    evaluators = []
    for prompt in all_prompts:
        name_lower = prompt["name"].lower()
        labels = [l.lower() for l in prompt.get("labels", [])]
        
        # Check if it's an evaluator prompt
        is_evaluator = (
            "evaluator" in name_lower or
            "eval" in name_lower or
            "evaluator" in labels or
            "scorer" in name_lower or
            "judge" in name_lower
        )
        
        if is_evaluator:
            evaluators.append(prompt)
    
    logger.info(f"Found {len(evaluators)} evaluator prompts")
    return evaluators


def get_prompt(name: str, label: str = "production") -> Optional[Any]:
    """
    Fetch a specific prompt from LangFuse.
    
    Args:
        name: Prompt name
        label: Prompt label (default: "production")
        
    Returns:
        Prompt object or None if not found
    """
    client = _get_langfuse_client()
    if not client:
        return None
    
    try:
        prompt = client.get_prompt(name, label=label)
        return prompt
    except Exception as e:
        logger.error(f"Failed to fetch prompt '{name}': {e}")
        return None


def run_experiment(
    dataset_name: str,
    experiment_name: str,
    task_func,
    evaluators: list = None,
    run_evaluators: list = None,
    max_concurrency: int = 4,
    metadata: dict = None,
) -> Optional[Any]:
    """
    Run an experiment on a LangFuse dataset using the SDK experiment runner.
    
    Args:
        dataset_name: Name of the dataset in LangFuse
        experiment_name: Name for this experiment run
        task_func: Function to execute for each dataset item
        evaluators: List of item-level evaluator functions
        run_evaluators: List of run-level evaluator functions
        max_concurrency: Maximum concurrent executions
        metadata: Additional metadata for the experiment
        
    Returns:
        Experiment result object or None if failed
    """
    client = _get_langfuse_client()
    if not client:
        return None
    
    try:
        # Get the dataset
        dataset = client.get_dataset(dataset_name)
        if not dataset:
            logger.error(f"Dataset '{dataset_name}' not found")
            return None
        
        # Generate unique run name with timestamp
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        run_name = f"{experiment_name}_{timestamp}"
        
        # Run the experiment
        result = dataset.run_experiment(
            name=experiment_name,
            run_name=run_name,
            task=task_func,
            evaluators=evaluators or [],
            run_evaluators=run_evaluators or [],
            max_concurrency=max_concurrency,
            metadata=metadata or {},
        )
        
        # Flush to ensure all data is sent
        client.flush()
        
        logger.info(f"Experiment '{experiment_name}' completed successfully with run_name: {run_name}")
        
        # Extract dataset run ID from result
        dataset_run_id = None
        try:
            dataset_run_id = getattr(result, 'id', None) or getattr(result, 'dataset_run_id', None)
            if dataset_run_id:
                logger.info(f"Dataset run ID: {dataset_run_id}")
        except Exception as e:
            logger.warning(f"Could not extract dataset run ID: {e}")
        
        # Extract trace IDs from the result for later score fetching
        trace_ids = []
        item_results = []
        try:
            # The result object has item_results with trace info
            # ExperimentItemResult has: item, output, evaluations, trace_id, dataset_run_id
            # item is a DatasetItemClient with: id, input, expected_output, metadata, dataset_id
            if hasattr(result, 'item_results'):
                for item_result in result.item_results:
                    trace_id = getattr(item_result, 'trace_id', None)
                    observation_id = getattr(item_result, 'observation_id', None)
                    if trace_id:
                        trace_ids.append(trace_id)
                    
                    # Extract input from item_result.item (DatasetItemClient)
                    item_input = {}
                    ds_item_id = None
                    dataset_item = getattr(item_result, 'item', None)
                    if dataset_item:
                        # DatasetItemClient has .input and .id
                        if hasattr(dataset_item, 'input') and dataset_item.input:
                            item_input = dataset_item.input
                        if hasattr(dataset_item, 'id'):
                            ds_item_id = dataset_item.id
                        logger.info(f"  Dataset item id={ds_item_id}, input keys={list(item_input.keys()) if isinstance(item_input, dict) else 'N/A'}")
                    
                    item_data = {
                        "trace_id": trace_id,
                        "observation_id": observation_id,
                        "output": getattr(item_result, 'output', None),
                        "input": item_input,
                        "dataset_item_id": ds_item_id,
                    }
                    # Get evaluations if available
                    if hasattr(item_result, 'evaluations'):
                        item_data["evaluations"] = [
                            {"name": e.name, "value": e.value, "comment": getattr(e, 'comment', '')}
                            for e in item_result.evaluations
                        ]
                    item_results.append(item_data)
            logger.info(f"Extracted {len(trace_ids)} trace IDs from experiment result")
        except Exception as e:
            logger.warning(f"Could not extract trace IDs from result: {e}")
        
        # Return both result and run_name for score polling
        return {
            "result": result,
            "run_name": run_name,
            "dataset_name": dataset_name,
            "experiment_name": experiment_name,
            "dataset_run_id": dataset_run_id,
            "trace_ids": trace_ids,
            "item_results": item_results,
        }
        
    except Exception as e:
        logger.error(f"Failed to run experiment: {e}")
        raise


def get_experiment_results(dataset_name: str, run_name: str = None) -> list[dict]:
    """
    Fetch results from a completed experiment.
    
    Args:
        dataset_name: Name of the dataset
        run_name: Optional specific run name (if None, gets latest)
        
    Returns:
        List of result dicts with scores and outputs
    """
    client = _get_langfuse_client()
    if not client:
        return []
    
    try:
        dataset = client.get_dataset(dataset_name)
        if not dataset:
            return []
        
        # Get dataset runs
        runs = dataset.runs if hasattr(dataset, "runs") else []
        
        if not runs:
            return []
        
        # Filter to specific run if provided
        if run_name:
            runs = [r for r in runs if r.name == run_name]
        
        results = []
        for run in runs:
            run_info = {
                "run_name": run.name,
                "created_at": getattr(run, "created_at", None),
                "metadata": getattr(run, "metadata", {}),
            }
            results.append(run_info)
        
        return results
        
    except Exception as e:
        logger.error(f"Failed to get experiment results: {e}")
        return []


def get_dataset_run_items(dataset_name: str, run_name: str) -> list[dict]:
    """
    Get individual item results from a dataset run.
    
    Uses the Langfuse SDK: first tries datasets.get_run() for run details
    with trace IDs, then fetches scores per trace.
    
    Args:
        dataset_name: Name of the dataset
        run_name: Name of the run
        
    Returns:
        List of item results with inputs, outputs, and scores
    """
    client = _get_langfuse_client()
    if not client:
        return []
    
    try:
        # Get the dataset run with items via SDK
        run = client.api.datasets.get_run(dataset_name, run_name)
        
        if not run:
            logger.warning(f"Run '{run_name}' not found in dataset '{dataset_name}'")
            return get_scores_from_traces(dataset_name, run_name)
        
        # DatasetRunWithItems has .dataset_run_items
        run_items = getattr(run, "dataset_run_items", []) or []
        
        if not run_items:
            logger.warning(f"No run items found, trying trace-based approach")
            return get_scores_from_traces(dataset_name, run_name)
        
        items = []
        for item in run_items:
            trace_id = getattr(item, "trace_id", None)
            
            # Fetch scores for this trace
            scores = get_all_scores_for_trace(trace_id) if trace_id else []
            
            items.append({
                "id": getattr(item, "id", None),
                "input": {},  # Run items don't carry input directly
                "output": None,
                "expected_output": None,
                "scores": scores,
                "trace_id": trace_id,
            })
        
        if items:
            logger.info(f"Retrieved {len(items)} items via SDK for run '{run_name}'")
        
        return items
        
    except Exception as e:
        logger.warning(f"SDK method failed, trying trace-based approach: {e}")
        return get_scores_from_traces(dataset_name, run_name)


def get_scores_from_traces(dataset_name: str, run_name: str) -> list[dict]:
    """
    Alternative method: Get scores by fetching traces linked to the dataset run.
    
    Uses the Langfuse SDK typed API client (trace.list + scores.get_many).
    
    Works around API limitations by:
    1. Fetching recent traces with the dataset/run tags
    2. Getting scores attached to those traces
    """
    client = _get_langfuse_client()
    if not client:
        return []
    
    try:
        response = client.api.trace.list(limit=50)
        traces = response.data or []
        
        logger.debug(f"Fetched {len(traces)} total traces, filtering for dataset/run match")
        
        items = []
        for trace in traces:
            metadata = getattr(trace, "metadata", None) or {}
            tags = getattr(trace, "tags", None) or []
            
            is_matching = (
                run_name in str(metadata) or
                dataset_name in str(metadata) or
                run_name in str(tags) or
                dataset_name in str(tags)
            )
            
            if not is_matching:
                continue
            
            trace_id = trace.id
            if not trace_id:
                continue
            
            scores = get_all_scores_for_trace(trace_id)
            
            items.append({
                "id": trace_id,
                "input": getattr(trace, "input", {}),
                "output": getattr(trace, "output", None),
                "expected_output": None,
                "scores": scores,
                "trace_id": trace_id,
            })
        
        if items:
            total_scores = sum(len(item.get("scores", [])) for item in items)
            logger.info(f"Retrieved {len(items)} items via trace-based approach ({total_scores} total scores)")
        
        return items
        
    except Exception as e:
        logger.error(f"Failed to get scores from traces: {e}")
        return []


def poll_for_scores(
    dataset_name: str,
    run_name: str,
    expected_items: int = 0,
    max_wait_seconds: int = 300,
    poll_interval: int = 5,
    initial_delay: int = 10,
    min_evaluators_per_item: int = 1,
) -> tuple[list[dict], bool]:
    """
    Poll for experiment scores with timeout and exponential backoff.
    
    LangFuse evaluators run asynchronously after traces are created.
    This function waits for scores to be populated with intelligent retry logic.
    
    Args:
        dataset_name: Name of the dataset
        run_name: Name of the experiment run
        expected_items: Number of items to expect scores for (0 = any)
        max_wait_seconds: Maximum time to wait for scores
        poll_interval: Initial seconds between polling attempts (increases with backoff)
        initial_delay: Initial delay before first poll (let evaluators start)
        min_evaluators_per_item: Minimum number of evaluator scores expected per item
        
    Returns:
        Tuple of (items_with_scores, all_scored)
        - items_with_scores: List of item dicts with scores
        - all_scored: True if all expected items have enough scores
    """
    import time
    
    logger.info(f"Starting score polling for run '{run_name}'")
    logger.info(f"Waiting {initial_delay}s for LangFuse evaluators to start processing...")
    time.sleep(initial_delay)
    
    start_time = time.time()
    last_items = []
    last_progress_marker: tuple[int, int, int] | None = None
    stalled_iterations = 0
    max_stalled_iterations = 12  # Allow ~2-3 min of stall since LangFuse evaluators can take time
    current_interval = poll_interval
    max_interval = 30  # Cap backoff at 30 seconds
    iteration = 0
    stable_full_score_iterations = 0
    required_stable_full_score_iterations = 2
    
    while (time.time() - start_time) < max_wait_seconds:
        iteration += 1
        elapsed = time.time() - start_time
        
        try:
            items = get_dataset_run_items(dataset_name, run_name)
        except Exception as e:
            logger.warning(f"Failed to fetch items (attempt {iteration}): {e}")
            time.sleep(current_interval)
            current_interval = min(current_interval * 1.5, max_interval)
            continue
        
        if not items:
            logger.warning(f"No items returned from dataset run (attempt {iteration})")
            time.sleep(current_interval)
            continue
        
        items = _merge_polled_items(last_items, items)

        # Count items with scores
        total_count = len(items)
        items_with_scores = []
        items_with_full_scores = []
        total_score_count = 0
        
        for item in items:
            scores = item.get("scores", [])
            score_count = len(scores)
            total_score_count += score_count
            
            if score_count > 0:
                items_with_scores.append(item)
                if score_count >= min_evaluators_per_item:
                    items_with_full_scores.append(item)
        
        scored_count = len(items_with_scores)
        fully_scored_count = len(items_with_full_scores)
        
        # Log detailed progress
        logger.info(
            f"[{elapsed:.0f}s] Poll #{iteration}: "
            f"{scored_count}/{total_count} items have scores, "
            f"{fully_scored_count}/{total_count} fully scored, "
            f"{total_score_count} total scores"
        )
        
        # Log per-trace details (DEBUG level to avoid spam)
        for item in items:
            trace_id = item.get("trace_id", "unknown")[:8]
            scores = item.get("scores", [])
            if scores:
                score_names = [s.get("name", "?") for s in scores]
                logger.debug(f"  Trace {trace_id}...: {len(scores)} scores ({', '.join(score_names)})")
            else:
                logger.debug(f"  Trace {trace_id}...: no scores yet")
        
        # Check completion criteria
        target_items = expected_items if expected_items > 0 else total_count
        progress_marker = (scored_count, fully_scored_count, total_score_count)

        if fully_scored_count >= target_items:
            if progress_marker == last_progress_marker:
                stable_full_score_iterations += 1
            else:
                stable_full_score_iterations = 0

            if stable_full_score_iterations >= required_stable_full_score_iterations:
                logger.info(
                    "✓ All %s items have >= %s scores and totals stabilized at %s scores",
                    target_items,
                    min_evaluators_per_item,
                    total_score_count,
                )
                return items, True

            logger.info(
                "All %s items have >= %s scores; waiting for score totals to stabilize (%s/%s)",
                target_items,
                min_evaluators_per_item,
                stable_full_score_iterations + 1,
                required_stable_full_score_iterations + 1,
            )

        # Detect stall (no progress)
        if progress_marker == last_progress_marker:
            stalled_iterations += 1
            logger.debug(f"No progress for {stalled_iterations} iterations")
            
            # If stalled for a while, try fetching scores directly from traces
            if stalled_iterations >= 6:
                logger.info("Attempting direct trace score fetch for items without scores...")
                items = _merge_polled_items(last_items, _enrich_items_with_direct_scores(items))
                
                # Recount after enrichment
                items_with_scores = [i for i in items if i.get("scores")]
                scored_count = len(items_with_scores)
                total_score_count = sum(len(i.get("scores", [])) for i in items)
                fully_scored_count = len([
                    i for i in items if len(i.get("scores", [])) >= min_evaluators_per_item
                ])
                progress_marker = (scored_count, fully_scored_count, total_score_count)
                
                if progress_marker != last_progress_marker:
                    logger.info(f"Direct fetch found additional scores: {scored_count}/{total_count}")
                    stalled_iterations = 0
            
            if stalled_iterations >= max_stalled_iterations:
                remaining = target_items - scored_count
                logger.warning(
                    f"Score polling stalled after {elapsed:.0f}s: "
                    f"{scored_count}/{target_items} items scored, {remaining} missing"
                )
                return items, False
        else:
            stalled_iterations = 0
            stable_full_score_iterations = 0 if fully_scored_count < target_items else stable_full_score_iterations
            # Reset backoff on progress
            current_interval = poll_interval
        
        last_progress_marker = progress_marker
        last_items = items
        
        # Apply backoff
        time.sleep(current_interval)
        if stalled_iterations > 0:
            current_interval = min(current_interval * 1.2, max_interval)
    
    # Timeout reached
    elapsed = time.time() - start_time
    final_count = len([i for i in last_items if i.get("scores")])
    logger.warning(
        f"Score polling timed out after {elapsed:.1f}s: "
        f"{final_count}/{len(last_items)} items have scores"
    )
    return last_items, False


def _enrich_items_with_direct_scores(items: list[dict]) -> list[dict]:
    """
    For items without scores, try fetching scores directly from LangFuse API.
    
    This is a fallback when get_dataset_run_items doesn't return scores
    but they might exist on the trace.
    """
    enriched = []
    for item in items:
        if item.get("scores"):
            enriched.append(item)
            continue
        
        trace_id = item.get("trace_id")
        if not trace_id:
            enriched.append(item)
            continue
        
        try:
            # Fetch scores directly for this trace
            direct_scores = get_all_scores_for_trace(trace_id)
            if direct_scores:
                # Convert to expected format
                item["scores"] = [
                    {
                        "name": s.get("name"),
                        "value": s.get("value"),
                        "comment": s.get("comment"),
                    }
                    for s in direct_scores
                ]
                logger.debug(f"Direct fetch found {len(direct_scores)} scores for trace {trace_id[:8]}...")
        except Exception as e:
            logger.debug(f"Failed to fetch scores for trace {trace_id[:8]}...: {e}")
        
        enriched.append(item)
    
    return enriched


def get_all_scores_for_trace(trace_id: str) -> list[dict]:
    """
    Get all scores for a trace, including observation-level scores.
    
    Uses the Langfuse SDK typed API clients (scores.get_many, observations.get_many).
    
    LangFuse evaluators may attach scores to:
    1. The trace itself
    2. Observations (generations, spans) within the trace
    
    The scores.get_many(trace_id=...) returns all scores associated with
    a trace (both trace-level and observation-level), so we only need
    one call. Observation-level fetching is a fallback if the traceId
    query returns empty.

    Deduplicates by score ID to avoid double-counting.
    """
    client = _get_langfuse_client()
    if not client:
        return []
    
    seen_ids: set[str] = set()
    all_scores: list[dict] = []

    def _add_score(score_obj, level: str, obs_id: str | None = None):
        sid = getattr(score_obj, "id", None)
        if sid and sid in seen_ids:
            return
        if sid:
            seen_ids.add(sid)
        entry: dict = {
            "id": sid,
            "name": getattr(score_obj, "name", None),
            "value": getattr(score_obj, "value", None),
            "comment": getattr(score_obj, "comment", None),
            "source": getattr(score_obj, "source", None),
            "created_at": str(getattr(score_obj, "created_at", "")),
            "level": level,
        }
        if obs_id:
            entry["observation_id"] = obs_id
        all_scores.append(entry)

    try:
        # Fetch all scores linked to this trace (includes both trace-level
        # and observation-level scores in a single response).
        response = _get_trace_scores_response(client, trace_id)
        score_items = getattr(response, "data", response) or []

        for score in score_items:
            obs_id = getattr(score, "observation_id", None)
            lvl = "observation" if obs_id else "trace"
            _add_score(score, lvl, obs_id)
        
        if all_scores:
            logger.debug(f"Trace {trace_id[:8]}... has {len(all_scores)} scores")
        
    except Exception as e:
        logger.warning(f"Failed to get scores for trace {trace_id[:8]}...: {e}")
    
    return all_scores


def get_trace(trace_id: str) -> Optional[Any]:
    """
    Fetch a trace by ID from Langfuse.
    """
    client = _get_langfuse_client()
    if not client:
        return None

    try:
        return client.api.trace.get(trace_id)
    except Exception as e:
        logger.debug(f"Failed to fetch trace {trace_id[:8]}...: {e}")
        return None


def enqueue_trace_score_configs(
    trace_id: str,
    score_config_ids: Optional[list[str]] = None,
) -> int:
    """
    Enqueue configured evaluator score jobs for an existing trace.

    Args:
        trace_id: Target trace ID
        score_config_ids: Optional explicit score config IDs. If omitted,
            falls back to EVAL_LANGFUSE_SCORE_CONFIG_IDS env var.

    Returns:
        Number of score jobs successfully enqueued.
    """
    client = _get_langfuse_client()
    if not client:
        return 0

    create_score = getattr(client, "create_score", None) or getattr(client, "score", None)
    if not create_score:
        logger.warning("Langfuse SDK does not support create_score")
        return 0

    config_ids = score_config_ids if score_config_ids is not None else _get_score_config_ids()
    if not config_ids:
        logger.info("Skipping score enqueue because no score config IDs were provided")
        return 0

    queued = 0
    for config_id in config_ids:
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
            queued += 1
        except Exception as e:
            logger.warning(
                "Failed to enqueue score for trace %s config %s: %s",
                trace_id[:8],
                config_id,
                e,
            )
    return queued


def get_trace_scores(trace_id: str) -> list[dict]:
    """
    Get scores for a specific trace.
    
    Uses the Langfuse SDK score listing API.
    
    Args:
        trace_id: The trace ID to get scores for
        
    Returns:
        List of score dicts with name, value, comment, etc.
    """
    client = _get_langfuse_client()
    if not client:
        return []
    
    try:
        response = client.api.scores.get_many(trace_id=trace_id)
        
        raw_scores = response.data or []
        logger.debug(f"Trace {trace_id[:8]}... returned {len(raw_scores)} scores")
        
        scores = []
        for score in raw_scores:
            scores.append({
                "name": getattr(score, "name", None),
                "value": getattr(score, "value", None),
                "comment": getattr(score, "comment", None),
                "source": getattr(score, "source", None),
                "created_at": str(getattr(score, "created_at", "")),
            })
        
        return scores
        
    except Exception as e:
        logger.error(f"Failed to get trace scores for {trace_id[:8]}...: {e}")
        return []


def get_scores_for_experiment(experiment_result: dict, wait_for_async: bool = True, max_wait_seconds: int = 60) -> list[dict]:
    """
    Get scores for an experiment using the trace IDs captured during the run.
    
    This is the most reliable method to fetch scores because it uses
    the trace IDs directly from the experiment result.
    
    Args:
        experiment_result: Dict returned by run_experiment() containing trace_ids
        wait_for_async: Whether to wait for async evaluators
        max_wait_seconds: Maximum time to wait for async scores
        
    Returns:
        List of item dicts with scores attached
    """
    import time
    
    trace_ids = experiment_result.get("trace_ids", [])
    item_results = experiment_result.get("item_results", [])
    
    if not trace_ids:
        logger.warning("No trace IDs available in experiment result")
        return []
    
    logger.info(f"Fetching scores for {len(trace_ids)} traces")
    
    # Wait a bit for async evaluators to run
    if wait_for_async:
        logger.info(f"Waiting {min(15, max_wait_seconds)}s for LangFuse async evaluators...")
        time.sleep(min(15, max_wait_seconds))
    
    all_items = []
    start_time = time.time()
    
    for idx, trace_id in enumerate(trace_ids):
        # Get item info if available
        item_info = item_results[idx] if idx < len(item_results) else {}
        
        scores = []
        # Poll for scores with timeout per trace
        attempts = 0
        while attempts < 3 and (time.time() - start_time) < max_wait_seconds:
            scores = get_trace_scores(trace_id)
            if scores:
                break
            attempts += 1
            if attempts < 3:
                time.sleep(5)  # Wait before retry
        
        item = {
            "trace_id": trace_id,
            "input": item_info.get("input", {}),
            "output": item_info.get("output"),
            "scores": scores,
            # Include inline evaluations from the experiment runner
            "evaluations": item_info.get("evaluations", []),
        }
        all_items.append(item)
    
    scored_count = len([i for i in all_items if i.get("scores")])
    logger.info(f"Retrieved scores for {scored_count}/{len(all_items)} items")
    
    return all_items
