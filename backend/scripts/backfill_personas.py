#!/usr/bin/env python3
"""
Backfill legacy persona dataset items to the structured persona shape.

Iterates every LangFuse dataset (optionally filtered by org / dataset name),
finds items with the legacy {persona, goal, constraints} shape, asks Gemini
to infer plausible structured fields (name, title, age_range, company,
industry, pain_points), and upserts the structured payload back to LangFuse
plus the local eval_dataset_items mirror.

Skips:
  - items already in structured shape (idempotent re-runs are safe)
  - items not shaped like a persona (no "persona" key)

Never touches eval_run_items.input_vars (per-run historical snapshots).

Usage:
    python -m scripts.backfill_personas --organization-id <uuid> --limit 5 --verbose
    python -m scripts.backfill_personas --organization-id <uuid> --no-dry-run
    python -m scripts.backfill_personas --no-dry-run
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import Optional

from sqlalchemy import text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from google import genai
from google.genai import types as genai_types

from evals.schemas import GeneratedPersona, PERSONA_AGE_RANGES
from evals.services import EVAL_PERSONA_MODEL, _strip_json_code_fence
from evaluators.eval_db_service import _get_engine
from evaluators.langfuse_evaluator_service import _get_langfuse_client
from evaluators.persona_formatter import is_structured_persona

logger = logging.getLogger(__name__)


def _extract_org_id_from_metadata(metadata: object) -> Optional[str]:
    if isinstance(metadata, dict):
        val = metadata.get("organization_id")
        return str(val) if val is not None else None
    return None


def _build_conversion_prompt(legacy: dict) -> str:
    persona_text = str(legacy.get("persona") or "").strip()
    goal_text = str(legacy.get("goal") or "").strip()
    constraints_text = str(legacy.get("constraints") or "").strip()
    age_options = ", ".join(f'"{v}"' for v in PERSONA_AGE_RANGES)

    return f"""You are converting a legacy free-form persona into a structured synthetic-buyer persona for sales agent evaluation.

LEGACY PERSONA:
persona: {persona_text}
goal: {goal_text}
constraints: {constraints_text}

Produce ONE structured persona JSON object with these fields and no others:
- "name" (string, realistic full name — infer plausibly from the persona description)
- "title" (string, job title — infer from the persona description)
- "age_range" (string, one of: {age_options})
- "company" (string, plausible company name fitting the persona)
- "industry" (string, the company's industry)
- "goal" (string)
- "pain_points" (string, the concrete problem they are trying to solve)
- "constraints" (string)

CRITICAL RULES:
- PRESERVE the original "goal" text VERBATIM if it is non-empty; otherwise infer a specific, actionable goal from the persona text.
- PRESERVE the original "constraints" text VERBATIM if it is non-empty; otherwise return an empty string for constraints.
- Infer "name", "title", "company", "industry", "age_range", "pain_points" from the legacy persona text. Stay internally consistent with what the persona text describes (title fits role, industry fits company, etc.).
- Use the EXACT enum values listed above for "age_range" (case-sensitive).
- Return ONLY the JSON object. No surrounding prose, no code fences."""


def _convert_legacy_to_structured(legacy: dict) -> GeneratedPersona:
    """One Gemini call with retry-once. Returns a validated GeneratedPersona."""
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY not configured")

    client = genai.Client(api_key=api_key)
    prompt = _build_conversion_prompt(legacy)
    config = genai_types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=GeneratedPersona,
    )

    last_error: Optional[Exception] = None
    raw_text = ""
    for attempt in (1, 2):
        try:
            response = client.models.generate_content(
                model=EVAL_PERSONA_MODEL,
                contents=prompt,
                config=config,
            )
            raw_text = (response.text or "").strip()
            payload = json.loads(_strip_json_code_fence(raw_text))
            return GeneratedPersona.model_validate(payload)
        except Exception as exc:
            last_error = exc
            logger.warning(
                "Conversion attempt %d failed: %s; raw=%s",
                attempt,
                exc,
                raw_text[:300],
            )

    raise ValueError(f"Failed to convert persona after retry: {last_error}")


def _print_terse(item_id: str, dataset_name: str, legacy: dict, structured: GeneratedPersona) -> None:
    legacy_excerpt = str(legacy.get("persona") or "")[:80]
    print(
        f"[{item_id}] would convert in '{dataset_name}': "
        f"\"{legacy_excerpt}...\" "
        f"→ {structured.name}, {structured.title} @ {structured.company} "
        f"({structured.industry}, {structured.age_range})"
    )


def _print_verbose(
    item_id: str,
    dataset_name: str,
    org_id: Optional[str],
    legacy: dict,
    structured: GeneratedPersona,
) -> None:
    print(f"\n[langfuse-id: {item_id}]  dataset='{dataset_name}'  org={org_id}")
    print("  legacy:")
    for key in ("persona", "goal", "constraints"):
        val = str(legacy.get(key) or "")
        print(f"    {key}: {val!r}")
    print("  → structured:")
    for key, val in structured.model_dump().items():
        print(f"    {key}: {val!r}")


def _update_local_mirror(item_id: str, structured: GeneratedPersona) -> None:
    """UPDATE the local row if it exists. Never inserts.

    If a local row does not exist for this LangFuse item, we leave local
    untouched — future eval runs that touch this item will create the
    mirror row via the existing _upsert_local_eval_dataset_item flow.
    """
    engine = _get_engine()
    with engine.connect() as conn:
        conn.execute(
            text(
                """
                UPDATE eval_dataset_items
                SET input_vars = :input_vars, updated_at = NOW()
                WHERE langfuse_item_id = :item_id
                """
            ),
            {"input_vars": json.dumps(structured.model_dump()), "item_id": item_id},
        )
        conn.commit()


def _print_summary(stats: dict, dry_run: bool) -> None:
    print("\n" + "=" * 60)
    print(f"Persona backfill summary (dry_run={dry_run})")
    print(f"  Items scanned:                   {stats['scanned']}")
    print(f"  Skipped (already structured):    {stats['skipped_structured']}")
    print(f"  Skipped (not persona-shaped):    {stats['skipped_not_persona']}")
    if dry_run:
        print(f"  Would convert:                   {stats['would_convert']}")
    else:
        print(f"  Converted:                       {stats['converted']}")
    print(f"  Failed (logged above):           {stats['failed']}")
    print("=" * 60)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill legacy persona dataset items to the structured persona shape.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=True,
        help="Default ON. Print proposed conversions without writing.",
    )
    parser.add_argument(
        "--no-dry-run",
        dest="dry_run",
        action="store_false",
        help="Actually write conversions to LangFuse + local DB.",
    )
    parser.add_argument(
        "--organization-id",
        default=None,
        help="Restrict to one org (matches LangFuse dataset metadata.organization_id).",
    )
    parser.add_argument(
        "--dataset-name",
        default=None,
        help="Restrict to one dataset by exact name.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Stop after this many successful conversions (or proposals in dry-run).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        default=False,
        help="Print full per-item legacy → structured diff.",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    client = _get_langfuse_client()
    if not client:
        sys.exit("LangFuse client unavailable; check LANGFUSE_* env vars.")

    stats = {
        "scanned": 0,
        "skipped_structured": 0,
        "skipped_not_persona": 0,
        "would_convert": 0,
        "converted": 0,
        "failed": 0,
    }

    try:
        list_response = client.api.datasets.list()
    except Exception as exc:
        sys.exit(f"Failed to list LangFuse datasets: {exc}")
    datasets = getattr(list_response, "data", None) or []

    limit_hit = False
    for dataset_summary in datasets:
        if limit_hit:
            break

        ds_name = getattr(dataset_summary, "name", None)
        if not ds_name:
            continue
        ds_metadata = getattr(dataset_summary, "metadata", None)
        org_id = _extract_org_id_from_metadata(ds_metadata)

        if args.organization_id and org_id != args.organization_id:
            continue
        if args.dataset_name and ds_name != args.dataset_name:
            continue

        try:
            full = client.get_dataset(ds_name)
        except Exception as exc:
            logger.warning("Failed to fetch dataset '%s': %s", ds_name, exc)
            continue
        items = getattr(full, "items", None) or []

        for item in items:
            item_id = getattr(item, "id", None)
            item_input = getattr(item, "input", None)
            if not item_id:
                continue

            stats["scanned"] += 1

            if is_structured_persona(item_input):
                stats["skipped_structured"] += 1
                continue
            if not (isinstance(item_input, dict) and item_input.get("persona")):
                stats["skipped_not_persona"] += 1
                continue

            try:
                structured = _convert_legacy_to_structured(item_input)
            except Exception as exc:
                logger.error("[%s] conversion failed: %s", item_id, exc)
                stats["failed"] += 1
                continue

            if args.dry_run:
                if args.verbose:
                    _print_verbose(item_id, ds_name, org_id, item_input, structured)
                else:
                    _print_terse(item_id, ds_name, item_input, structured)
                stats["would_convert"] += 1
                if args.limit and stats["would_convert"] >= args.limit:
                    limit_hit = True
                    break
                continue

            try:
                client.create_dataset_item(
                    id=item_id,
                    dataset_name=ds_name,
                    input=structured.model_dump(),
                )
                _update_local_mirror(item_id, structured)
            except Exception as exc:
                logger.error("[%s] write failed: %s", item_id, exc)
                stats["failed"] += 1
                continue

            stats["converted"] += 1
            logger.info("[%s] converted in dataset '%s'", item_id, ds_name)
            if args.limit and stats["converted"] >= args.limit:
                limit_hit = True
                break

    _print_summary(stats, args.dry_run)


if __name__ == "__main__":
    main()
