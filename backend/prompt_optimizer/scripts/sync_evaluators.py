"""
Sync evaluators from Langfuse to local config.

This script fetches all evaluators from Langfuse and updates the
static evaluator configuration file.

Usage:
    # Show what evaluators exist in Langfuse vs local config
    python -m prompt_optimizer.scripts.sync_evaluators --check
    
    # Update the local evaluators.py config file
    python -m prompt_optimizer.scripts.sync_evaluators --update
"""

import argparse
import asyncio
import os
from datetime import datetime, timezone

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), "../../../.env"))

from prompt_optimizer.services.trace_fetcher import TraceFetcher
from prompt_optimizer.evaluator_config.evaluators import get_all_evaluator_names


def classify_evaluator_type(name: str) -> str:
    """Classify evaluator type based on name."""
    if name.startswith("custom::"):
        return "custom"
    elif "Dataset" in name:
        return "dataset"
    elif "Traces" in name or "Trace" in name:
        return "traces"
    else:
        return "other"


def generate_evaluator_config_code(evaluators: list[dict]) -> str:
    """Generate Python code for evaluator config."""
    
    # Group by type
    dataset_evals = []
    traces_evals = []
    custom_evals = []
    other_evals = []
    
    for e in sorted(evaluators, key=lambda x: x["name"]):
        etype = classify_evaluator_type(e["name"])
        if etype == "dataset":
            dataset_evals.append(e)
        elif etype == "traces":
            traces_evals.append(e)
        elif etype == "custom":
            custom_evals.append(e)
        else:
            other_evals.append(e)
    
    lines = [
        '"""',
        'Static Evaluator Configuration.',
        '',
        'This file contains the cached list of evaluators from Langfuse.',
        'Instead of fetching evaluators dynamically each time, we use this static list.',
        '',
        'To update this list when evaluators change in Langfuse, run:',
        '    python -m prompt_optimizer.scripts.sync_evaluators --update',
        '"""',
        '',
        'from typing import NamedTuple',
        '',
        '',
        'class EvaluatorConfig(NamedTuple):',
        '    """Configuration for a single evaluator."""',
        '    name: str',
        '    evaluator_type: str  # "dataset", "traces", "custom", or "other"',
        '    description: str = ""',
        '',
        '',
        f'# Static list of evaluators - Last synced: {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")}',
        '# Run `python -m prompt_optimizer.scripts.sync_evaluators --update` to refresh',
        'EVALUATORS: list[EvaluatorConfig] = [',
    ]
    
    # Dataset evaluators
    if dataset_evals:
        lines.append('    # === Dataset Evaluators ===')
        for e in dataset_evals:
            lines.append('    EvaluatorConfig(')
            lines.append(f'        name="{e["name"]}",')
            lines.append('        evaluator_type="dataset",')
            lines.append(f'        description="Evaluates on dataset items",')
            lines.append('    ),')
    
    # Traces evaluators
    if traces_evals:
        lines.append('    ')
        lines.append('    # === Traces Evaluators ===')
        for e in traces_evals:
            lines.append('    EvaluatorConfig(')
            lines.append(f'        name="{e["name"]}",')
            lines.append('        evaluator_type="traces",')
            lines.append(f'        description="Evaluates on live traces",')
            lines.append('    ),')
    
    # Custom (backend-scored) evaluators
    if custom_evals:
        lines.append('    ')
        lines.append('    # === Custom (Backend-Scored) Evaluators ===')
        lines.append('    # Scored by custom_eval_service.py and uploaded to Langfuse.')
        lines.append('    # Pattern: custom::<set_slug>::<criterion_key>')
        for e in custom_evals:
            lines.append('    EvaluatorConfig(')
            lines.append(f'        name="{e["name"]}",')
            lines.append('        evaluator_type="custom",')
            lines.append(f'        description="Backend-scored custom evaluator",')
            lines.append('    ),')

    # Other evaluators
    if other_evals:
        lines.append('    ')
        lines.append('    # === Other Evaluators ===')
        for e in other_evals:
            lines.append('    EvaluatorConfig(')
            lines.append(f'        name="{e["name"]}",')
            lines.append('        evaluator_type="other",')
            lines.append(f'        description="General evaluator",')
            lines.append('    ),')
    
    lines.append(']')
    lines.append('')
    lines.append('')
    lines.append('def get_evaluator_names(')
    lines.append('    include_types: list[str] | None = None,')
    lines.append('    exclude_types: list[str] | None = None,')
    lines.append(') -> list[str]:')
    lines.append('    """')
    lines.append('    Get list of evaluator names, optionally filtered by type.')
    lines.append('    ')
    lines.append('    Args:')
    lines.append('        include_types: Only include these types (e.g., ["dataset", "traces"])')
    lines.append('        exclude_types: Exclude these types')
    lines.append('        ')
    lines.append('    Returns:')
    lines.append('        List of evaluator names')
    lines.append('    """')
    lines.append('    result = []')
    lines.append('    for e in EVALUATORS:')
    lines.append('        if include_types and e.evaluator_type not in include_types:')
    lines.append('            continue')
    lines.append('        if exclude_types and e.evaluator_type in exclude_types:')
    lines.append('            continue')
    lines.append('        result.append(e.name)')
    lines.append('    return result')
    lines.append('')
    lines.append('')
    lines.append('def get_all_evaluator_names() -> list[str]:')
    lines.append('    """Get all evaluator names."""')
    lines.append('    return [e.name for e in EVALUATORS]')
    lines.append('')
    lines.append('')
    lines.append('def get_evaluator_count() -> int:')
    lines.append('    """Get total number of evaluators."""')
    lines.append('    return len(EVALUATORS)')
    lines.append('')
    
    return '\n'.join(lines)


async def main():
    parser = argparse.ArgumentParser(description="Sync evaluators from Langfuse")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check for differences without updating",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="Update the evaluators.py config file",
    )
    args = parser.parse_args()
    
    if not args.check and not args.update:
        parser.print_help()
        print("\nSpecify --check or --update")
        return
    
    print("Fetching evaluators from Langfuse...")
    fetcher = TraceFetcher()
    langfuse_evaluators = await fetcher.get_all_evaluators()

    # Exclude one-off test evaluators that should not be in the config
    SKIP_NAMES = {"org_test"}

    def _should_skip(name: str) -> bool:
        return name in SKIP_NAMES

    langfuse_evaluators = [e for e in langfuse_evaluators if e.get("name") and not _should_skip(e["name"])]
    langfuse_names = {e["name"] for e in langfuse_evaluators}
    local_names = set(get_all_evaluator_names())
    
    # Compare
    new_in_langfuse = langfuse_names - local_names
    removed_from_langfuse = local_names - langfuse_names
    unchanged = langfuse_names & local_names
    
    print(f"\n=== Evaluator Sync Status ===")
    print(f"Total in Langfuse: {len(langfuse_names)}")
    print(f"Total in local config: {len(local_names)}")
    print(f"Unchanged: {len(unchanged)}")
    
    if new_in_langfuse:
        print(f"\n✅ New evaluators in Langfuse ({len(new_in_langfuse)}):")
        for name in sorted(new_in_langfuse):
            print(f"   + {name}")
    
    if removed_from_langfuse:
        print(f"\n⚠️  Evaluators removed from Langfuse ({len(removed_from_langfuse)}):")
        for name in sorted(removed_from_langfuse):
            print(f"   - {name}")
    
    if not new_in_langfuse and not removed_from_langfuse:
        print("\n✅ Local config is in sync with Langfuse!")
        return
    
    if args.update:
        print("\n📝 Updating evaluators.py...")
        
        config_path = os.path.join(
            os.path.dirname(__file__),
            "../evaluator_config/evaluators.py"
        )
        
        code = generate_evaluator_config_code(langfuse_evaluators)
        
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(code)
        
        print(f"✅ Updated {config_path}")
        print(f"   - Added {len(new_in_langfuse)} new evaluators")
        print(f"   - Removed {len(removed_from_langfuse)} evaluators")
    else:
        print("\nRun with --update to apply changes")


if __name__ == "__main__":
    asyncio.run(main())
