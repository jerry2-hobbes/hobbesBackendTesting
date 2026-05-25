"""List evaluators (static config or from Langfuse).

Usage:
    # List from static config (default, no API call)
    python -m prompt_optimizer.scripts.list_evaluators
    
    # List from Langfuse API
    python -m prompt_optimizer.scripts.list_evaluators --from-langfuse
"""

import argparse
import asyncio
import os

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), "../../../.env"))


async def list_from_langfuse():
    """Fetch evaluators from Langfuse API."""
    from prompt_optimizer.services.trace_fetcher import TraceFetcher
    
    fetcher = TraceFetcher()
    evaluators = await fetcher.get_all_evaluators()
    print(f"Found {len(evaluators)} evaluators in Langfuse:")
    for e in evaluators:
        if isinstance(e, dict):
            name = e.get("name", str(e))
            print(f"  - {name}")
        else:
            print(f"  - {e}")


def list_from_config():
    """List evaluators from static config."""
    from prompt_optimizer.evaluator_config.evaluators import EVALUATORS, get_evaluator_count
    
    print(f"Static evaluator config ({get_evaluator_count()} evaluators):")
    print("\n  Dataset Evaluators:")
    for e in EVALUATORS:
        if e.evaluator_type == "dataset":
            print(f"    - {e.name}")
    
    print("\n  Traces Evaluators:")
    for e in EVALUATORS:
        if e.evaluator_type == "traces":
            print(f"    - {e.name}")
    
    print("\n  Other Evaluators:")
    for e in EVALUATORS:
        if e.evaluator_type == "other":
            print(f"    - {e.name}")
    
    print("\nTo update this list from Langfuse, run:")
    print("  python -m prompt_optimizer.scripts.sync_evaluators --update")


async def main():
    parser = argparse.ArgumentParser(description="List evaluators")
    parser.add_argument(
        "--from-langfuse",
        action="store_true",
        help="Fetch evaluators from Langfuse API instead of static config",
    )
    args = parser.parse_args()
    
    if args.from_langfuse:
        await list_from_langfuse()
    else:
        list_from_config()


if __name__ == "__main__":
    asyncio.run(main())
