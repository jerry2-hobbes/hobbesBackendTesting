"""
Run the full optimization pipeline.

Usage:
    # Full run with staging upload
    python -m prompt_optimizer.scripts.run_optimization \
        --org-id aaca0efd-d49a-4179-887e-89d2d7853096 \
        --company-name "Demo Corp" \
        --since-days 7
"""

import asyncio
import argparse
import logging
import os
from datetime import datetime, timezone, timedelta

# Load environment variables
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), "../../../.env"))

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


async def run(args):
    """Run the optimization pipeline."""
    from prompt_optimizer.schemas.models import OptimizationConfig
    from prompt_optimizer.pipeline import PromptOptimizationPipeline
    
    print("\n" + "=" * 70)
    print("PROMPT OPTIMIZATION PIPELINE")
    print("=" * 70)
    
    # Build config
    since_date = None
    if args.since_days:
        since_date = datetime.now(timezone.utc) - timedelta(days=args.since_days)
    elif args.since_date:
        since_date = datetime.fromisoformat(args.since_date)

    config = OptimizationConfig(
        organization_id=args.org_id,
        company_name=args.company_name,
        since_date=since_date,
        score_threshold=args.threshold,
        min_failed_traces=args.min_traces,
        max_changes=args.max_changes,
        max_traces=args.max_traces,
    )
    
    print(f"\n📋 Configuration:")
    print(f"   Organization: {config.organization_id}")
    if config.company_name:
        print(f"   Company: {config.company_name}")
    print(f"   Score threshold: {config.score_threshold * 100:.0f}%")
    print(f"   Min failed traces: {config.min_failed_traces}")
    print(f"   Max traces to fetch: {config.max_traces}")
    print(f"   Max changes: {config.max_changes}")
    
    # Run pipeline
    print(f"\n🚀 Starting pipeline...")
    
    pipeline = PromptOptimizationPipeline()
    result = await pipeline.run(config)
    
    # Print results
    print(f"\n" + "=" * 70)
    print(f"RESULTS")
    print("=" * 70)
    
    print(f"\n📊 Run Summary:")
    print(f"   Run ID: {result.run_id}")
    print(f"   Status: {result.status.value}")
    print(f"   Duration: {result.duration_seconds:.1f}s" if result.duration_seconds else "")
    
    print(f"\n📈 Traces:")
    print(f"   Total fetched: {result.traces_fetched}")
    print(f"   With low scores: {result.traces_with_low_scores}")
    print(f"   Evaluators: {', '.join(result.evaluators_analyzed[:5])}")
    if len(result.evaluators_analyzed) > 5:
        print(f"              ... and {len(result.evaluators_analyzed) - 5} more")
    
    if result.feedback_output:
        print(f"\n🔍 Feedback Analysis:")
        print(f"   Failure patterns: {len(result.feedback_output.failure_patterns)}")
        print(f"   Responsible sections: {len(result.feedback_output.responsible_sections)}")
        for pattern in result.feedback_output.failure_patterns[:3]:
            print(f"     - [{pattern.severity.upper()}] {pattern.pattern_name}")
    
    if result.correction_output:
        print(f"\n✏️  Proposed Changes: {len(result.correction_output.changes)}")
        for change in result.correction_output.changes[:5]:
            print(f"     - {change.action.value.upper()} in {change.section_name}: {change.rationale[:50]}...")
    
    if result.rewriter_output:
        print(f"\n📝 Rewrite Results:")
        print(f"   Applied: {len(result.rewriter_output.changes_applied)}")
        print(f"   Skipped: {len(result.rewriter_output.changes_skipped)}")
        print(f"   Validation: {'✅ Passed' if result.rewriter_output.validation_passed else '❌ Failed'}")
    
    # Show diff between original and new prompt
    if result.original_prompt and result.new_prompt and result.original_prompt != result.new_prompt:
        print(f"\n" + "=" * 70)
        print("PROMPT DIFF (Changes Summary)")
        print("=" * 70)
        
        import difflib
        original_lines = result.original_prompt.splitlines()
        new_lines = result.new_prompt.splitlines()
        diff = list(difflib.unified_diff(
            original_lines, 
            new_lines, 
            fromfile='Original', 
            tofile='New',
            lineterm=''
        ))
        
        # Print diff (limit to 100 lines for readability)
        if diff:
            diff_output = '\n'.join(diff[:100])
            print(diff_output)
            if len(diff) > 100:
                print(f"\n... ({len(diff) - 100} more lines omitted)")
        else:
            print("No textual differences detected.")
        
        # Save diff to file
        diff_file = f"prompt_diff_{result.run_id[:8]}.txt"
        with open(diff_file, 'w', encoding='utf-8') as f:
            f.write('\n'.join(diff))
        print(f"\n📄 Full diff saved to: {diff_file}")
    
    if result.new_prompt_version:
        print(f"\n🎉 New Prompt:")
        print(f"   Version: {result.new_prompt_version}")
        print(f"   Label: {result.new_prompt_label}")
    
    if result.warnings:
        print(f"\n⚠️  Warnings:")
        for warning in result.warnings[:5]:
            print(f"   - {warning}")
    
    if result.error:
        print(f"\n❌ Error: {result.error}")
    
    print("\n" + "=" * 70)
    
    return result


def main():
    parser = argparse.ArgumentParser(description="Run Prompt Optimization Pipeline")
    parser.add_argument("--org-id", type=str, required=True, help="Organization ID")
    parser.add_argument("--company-name", type=str, help="Company name")
    parser.add_argument("--since-days", type=int, help="Days to look back")
    parser.add_argument("--since-date", type=str, help="Start date (ISO format)")
    parser.add_argument("--threshold", type=float, default=0.6, help="Score threshold (0-1)")
    parser.add_argument("--min-traces", type=int, default=10, help="Min low-score traces")
    parser.add_argument("--max-traces", type=int, default=1000, help="Max traces to fetch from Langfuse")
    parser.add_argument("--max-changes", type=int, default=5, help="Max changes to apply")
    parser.add_argument("--skip-upload", action="store_true", help="Update database but don't upload prompt to Langfuse")
    parser.add_argument("--show-full-diff", action="store_true", help="Show full prompt texts (old vs new)")
    
    args = parser.parse_args()
    
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
