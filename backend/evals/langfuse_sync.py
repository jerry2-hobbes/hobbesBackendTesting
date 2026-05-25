"""
Langfuse sync helpers for eval datasets and runs.
"""

from typing import Any, Dict, Iterable, Optional, Sequence
import logging

logger = logging.getLogger(__name__)


def _get_attr(obj: Any, names: Sequence[str]) -> Optional[Any]:
    for name in names:
        if hasattr(obj, name):
            return getattr(obj, name)
    return None


def _extract_id(obj: Any) -> Optional[str]:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get("id") or obj.get("dataset_id") or obj.get("run_id")
    return getattr(obj, "id", None) or getattr(obj, "dataset_id", None) or getattr(obj, "run_id", None)


def _call_method(obj: Any, names: Iterable[str], **kwargs) -> Any:
    for name in names:
        method = _get_attr(obj, [name])
        if method and callable(method):
            return method(**kwargs)
    return None


def create_dataset(langfuse: Any, name: str, description: Optional[str], metadata: Optional[Dict[str, Any]]) -> Any:
    # Try common API patterns across SDK versions
    namespace = _get_attr(langfuse, ["datasets", "dataset"])
    if namespace:
        result = _call_method(namespace, ["create", "create_dataset"], name=name, description=description, metadata=metadata)
        if result is not None:
            return result

    result = _call_method(
        langfuse,
        ["create_dataset", "dataset_create"],
        name=name,
        description=description,
        metadata=metadata,
    )
    if result is not None:
        return result

    raise ValueError("Langfuse client does not support dataset creation")


def create_dataset_item(
    langfuse: Any,
    dataset_name: str,
    input_vars: Dict[str, Any],
    expected_output: Optional[str],
    metadata: Optional[Dict[str, Any]],
) -> Any:
    payloads = [
        {
            "dataset_name": dataset_name,
            "input": input_vars,
            "expected_output": expected_output,
            "metadata": metadata,
        },
        {
            "datasetName": dataset_name,
            "input": input_vars,
            "expected_output": expected_output,
            "metadata": metadata,
        },
    ]

    namespace = _get_attr(langfuse, ["dataset_items", "dataset_item"])
    if namespace:
        for payload in payloads:
            try:
                result = _call_method(namespace, ["create", "create_dataset_item"], **payload)
                if result is not None:
                    return result
            except TypeError:
                continue

    dataset_namespace = _get_attr(langfuse, ["datasets", "dataset"])
    if dataset_namespace:
        for payload in payloads:
            try:
                result = _call_method(dataset_namespace, ["create_item", "create_dataset_item"], **payload)
                if result is not None:
                    return result
            except TypeError:
                continue

    for payload in payloads:
        try:
            result = _call_method(langfuse, ["create_dataset_item", "dataset_item_create"], **payload)
            if result is not None:
                return result
        except TypeError:
            continue

    raise ValueError("Langfuse client does not support dataset item creation")


def create_experiment_or_run(
    langfuse: Any,
    name: str,
    dataset_id: str,
    metadata: Optional[Dict[str, Any]],
    prompt_name: Optional[str] = None,
    prompt_version: Optional[str] = None,
) -> Any:
    namespace = _get_attr(langfuse, ["experiments", "experiment"])
    if namespace:
        result = _call_method(
            namespace,
            ["create", "create_experiment"],
            name=name,
            dataset_id=dataset_id,
            metadata=metadata,
            prompt=prompt_name,
            prompt_version=prompt_version,
        )
        if result is not None:
            return result

    result = _call_method(
        langfuse,
        ["create_experiment", "create_run"],
        name=name,
        dataset_id=dataset_id,
        metadata=metadata,
        prompt=prompt_name,
        prompt_version=prompt_version,
    )
    if result is not None:
        return result

    return None
