"""
Build shared user-side realism anchors from real transcript entries.

This script extracts user utterances from session transcripts, sanitizes them,
deduplicates, and writes a reusable anchor file consumed by transcript
generation when org-specific examples are missing.

Usage:
  python -m scripts.build_user_realism_anchors
  python -m scripts.build_user_realism_anchors --days-back 365 --max-examples 250
  python -m scripts.build_user_realism_anchors --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import asyncpg
from dotenv import load_dotenv


DEFAULT_OUTPUT_PATH = (
    Path(__file__).resolve().parents[1]
    / "evaluators"
    / "assets"
    / "default_user_realism_anchors.json"
)
DEFAULT_EXCLUDED_EMAIL_DOMAINS = (
    "hihobbes.com",
    "hihobbse.com",
    "hihobbes.ocm",
    "localhost",
    "example.com",
    "test.com",
    "fakename.com",
)


def _load_env() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    load_dotenv(repo_root / ".env")


def _build_dsn() -> str:
    database_url = (os.getenv("DATABASE_URL") or "").strip()
    if database_url:
        return database_url.replace("postgresql+asyncpg://", "postgresql://")

    host = (os.getenv("SUPABASE_DB_HOST") or "").strip()
    port = (os.getenv("SUPABASE_DB_PORT") or "6543").strip()
    name = (os.getenv("SUPABASE_DB_NAME") or "postgres").strip()
    user = (os.getenv("SUPABASE_DB_USER") or "").strip()
    password = (os.getenv("SUPABASE_DB_PASSWORD") or "").strip()
    if not all([host, user, password, name]):
        raise RuntimeError(
            "Missing DB credentials. Set DATABASE_URL or SUPABASE_DB_HOST/PORT/NAME/USER/PASSWORD."
        )
    return f"postgresql://{user}:{password}@{host}:{port}/{name}"


def _sanitize_text(text: str) -> str:
    cleaned = text.strip()
    cleaned = re.sub(r"\b[\w.\-+%]+@[\w.\-]+\.[A-Za-z]{2,}\b", "[EMAIL]", cleaned)
    cleaned = re.sub(r"\+?\d[\d\-\(\)\s]{7,}\d", "[PHONE]", cleaned)
    cleaned = re.sub(r"https?://\S+", "[LINK]", cleaned)
    cleaned = re.sub(r"\bhobbes(?:\s+ai|\s+platform|\s+backend)?\b", "the platform", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bhobbs\b", "the platform", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bask\s+hobb?e?s?\b", "the platform", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bask the platform\b", "the platform", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bdemos?\s+view\b", "the demo workflow", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bkey moments?\b", "key highlights", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bmcp\b", "integration interface", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bagent memory platforms?\b", "other platforms", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bhyperspell\b", "the product", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\blinear\b", "the product", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bplatform feature\b", "platform", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b(\w+)\s+\1\b", r"\1", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _is_candidate(text: str, min_chars: int, max_chars: int, min_words: int) -> bool:
    if not text:
        return False
    if any(ord(ch) > 127 for ch in text):
        return False
    if len(text) < min_chars or len(text) > max_chars:
        return False
    word_count = len(re.findall(r"\b\w+\b", text))
    if word_count < min_words:
        return False
    lower = text.lower()
    if re.fullmatch(r"[a-z][a-z'\-]{1,30}[.!]?", lower):
        return False
    if lower in {"hi", "hello", "hey", "yep", "yes", "no", "ok", "okay"}:
        return False
    first_token_match = re.match(r"^\W*([a-zA-Z']+)", lower)
    if first_token_match and first_token_match.group(1) in {"and", "or", "but", "into"}:
        return False
    if "[tool_call]" in lower or lower.startswith("toolcall:"):
        return False
    if lower.startswith("[system") or lower.startswith("system:"):
        return False
    if "<noise>" in lower or "<laugh>" in lower or "<inaudible>" in lower:
        return False
    if "user silent" in lower:
        return False
    if "end_conversation" in lower:
        return False
    if lower.startswith("agent:") or lower.startswith("assistant:"):
        return False
    if lower.startswith(("uh", "um", "hmm")):
        return False
    if "daddy" in lower:
        return False
    if "..." in text:
        return False
    noisy_markers = {
        "llist",
        "walk me to home",
        "robots will be",
        "fast casual options",
        "how about you? i'm sure it's the same",
    }
    if any(marker in lower for marker in noisy_markers):
        return False
    last_token_match = re.search(r"([a-zA-Z]+)\W*$", lower)
    if last_token_match:
        last_token = last_token_match.group(1)
        if last_token in {"and", "or", "but", "that", "with", "to", "the", "a", "an", "for", "of"}:
            return False
    if lower.startswith("yes") and word_count < (min_words + 3):
        return False
    if lower.startswith("no") and word_count < (min_words + 3):
        return False
    if re.search(r"\b(uh+|um+)\b", lower) and word_count < (min_words + 4):
        return False
    if re.search(r"\b([a-z]{1,6})\W+\1\W+\1\b", lower):
        return False
    if lower.endswith((" with my", " for my", " to my", " and my")):
        return False
    intent_patterns = [
        r"\bhow\b",
        r"\bwhat\b",
        r"\bcan\b",
        r"\bcould\b",
        r"\bwould\b",
        r"\bdo\b",
        r"\bdoes\b",
        r"\bwalk me\b",
        r"\bshow me\b",
        r"\blooking\b",
        r"\bwant\b",
        r"\bneed\b",
        r"\bintegrat",
        r"\barchitecture\b",
        r"\btimeline\b",
    ]
    if not any(re.search(pat, lower) for pat in intent_patterns):
        return False
    return True


def _dedupe_key(text: str) -> str:
    key = text.lower()
    key = re.sub(r"[^a-z0-9\s]", " ", key)
    key = re.sub(r"\s+", " ", key).strip()
    return key


def _email_domain(email: str | None) -> str:
    if not email or "@" not in email:
        return ""
    return email.rsplit("@", 1)[-1].strip().lower()


def _quality_score(text: str) -> float:
    lower = text.lower()
    word_count = len(re.findall(r"\b\w+\b", text))
    score = float(min(word_count, 30))
    if "?" in text:
        score += 2.0
    if "," in text or ";" in text:
        score += 0.5
    high_signal_terms = (
        "integrat",
        "timeline",
        "architecture",
        "workflow",
        "process",
        "crm",
        "sales",
        "demo",
        "qualif",
        "lead",
        "setup",
        "implement",
    )
    if any(term in lower for term in high_signal_terms):
        score += 2.0
    if lower.startswith(("can you", "how", "what", "we", "i'm", "we're")):
        score += 0.5
    if lower.startswith(("show me", "yeah", "yes")):
        score -= 0.5
    return score


async def _fetch_rows(
    dsn: str,
    days_back: int,
    row_limit: int,
) -> list[asyncpg.Record]:
    pool = await asyncpg.create_pool(
        dsn=dsn,
        min_size=1,
        max_size=4,
        statement_cache_size=0,
    )
    try:
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT
                    ste.text AS text,
                    ste.speaker AS speaker,
                    ste.session_recording_id AS session_recording_id,
                    sr.created_at AS created_at,
                    sr.organization_id AS organization_id,
                    sr.email AS email
                FROM session_transcript_entries ste
                JOIN session_recordings sr
                  ON sr.id = ste.session_recording_id
                WHERE sr.created_at >= NOW() - ($1::int * interval '1 day')
                  AND LOWER(COALESCE(ste.speaker, '')) IN ('user', 'visitor', 'customer', 'human')
                  AND ste.text IS NOT NULL
                ORDER BY sr.created_at DESC
                LIMIT $2
                """,
                days_back,
                row_limit,
            )
            return rows
    finally:
        await pool.close()


def _build_examples(
    rows: list[asyncpg.Record],
    max_examples: int,
    min_chars: int,
    max_chars: int,
    min_words: int,
    max_per_session: int,
    max_per_domain: int,
    excluded_domains: set[str],
) -> list[str]:
    seen: set[str] = set()
    staged: list[tuple[float, str, str, str]] = []

    for row in rows:
        raw_text = str(row.get("text") or "").strip()
        if not _is_candidate(
            raw_text,
            min_chars=min_chars,
            max_chars=max_chars,
            min_words=min_words,
        ):
            continue

        cleaned = _sanitize_text(raw_text)
        if not _is_candidate(
            cleaned,
            min_chars=min_chars,
            max_chars=max_chars,
            min_words=min_words,
        ):
            continue

        key = _dedupe_key(cleaned)
        if not key or key in seen:
            continue
        seen.add(key)
        session_id = str(row.get("session_recording_id") or "")
        domain = _email_domain(str(row.get("email") or ""))
        if domain and domain in excluded_domains:
            continue
        staged.append((_quality_score(cleaned), cleaned, session_id, domain))

    # Prefer higher-signal examples while keeping source diversity.
    staged.sort(key=lambda item: item[0], reverse=True)
    examples: list[str] = []
    per_session: dict[str, int] = defaultdict(int)
    per_domain: dict[str, int] = defaultdict(int)
    for _, cleaned, session_id, domain in staged:
        if session_id and per_session[session_id] >= max_per_session:
            continue
        if domain and per_domain[domain] >= max_per_domain:
            continue
        examples.append(cleaned)
        if session_id:
            per_session[session_id] += 1
        if domain:
            per_domain[domain] += 1
        if len(examples) >= max_examples:
            break

    return examples


def _write_output(path: Path, examples: list[str], source_rows: int) -> None:
    payload = {
        "version": 1,
        "description": "Shared user-side realism anchors extracted from real transcript entries.",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "session_transcript_entries",
        "source_row_count": source_rows,
        "examples": examples,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


async def _run(args: argparse.Namespace) -> int:
    _load_env()
    dsn = _build_dsn()

    excluded_domains = {
        domain.strip().lower()
        for domain in (args.exclude_email_domains or "").split(",")
        if domain.strip()
    }
    rows = await _fetch_rows(
        dsn=dsn,
        days_back=args.days_back,
        row_limit=args.row_limit,
    )
    examples = _build_examples(
        rows=rows,
        max_examples=args.max_examples,
        min_chars=args.min_chars,
        max_chars=args.max_chars,
        min_words=args.min_words,
        max_per_session=args.max_per_session,
        max_per_domain=args.max_per_domain,
        excluded_domains=excluded_domains,
    )

    print(f"Fetched rows: {len(rows)}")
    print(f"Built examples: {len(examples)}")

    preview = min(10, len(examples))
    if preview:
        print("\nPreview:")
        for idx, ex in enumerate(examples[:preview], start=1):
            print(f"{idx}. {ex}")

    out_path = Path(args.output).expanduser()
    if args.dry_run:
        print(f"\nDry run complete. Output path would be: {out_path}")
        return 0

    _write_output(out_path, examples, source_rows=len(rows))
    print(f"\nWrote anchors file: {out_path}")
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build shared user realism anchors from real transcripts.")
    parser.add_argument("--days-back", type=int, default=180, help="How many days of transcripts to scan.")
    parser.add_argument("--row-limit", type=int, default=5000, help="Max raw rows to fetch from DB.")
    parser.add_argument("--max-examples", type=int, default=150, help="Max deduplicated anchors to write.")
    parser.add_argument("--max-per-session", type=int, default=2, help="Max anchors pulled from a single session.")
    parser.add_argument("--max-per-domain", type=int, default=20, help="Max anchors pulled from one email domain.")
    parser.add_argument(
        "--exclude-email-domains",
        type=str,
        default=",".join(DEFAULT_EXCLUDED_EMAIL_DOMAINS),
        help="Comma-separated email domains to exclude from anchor extraction.",
    )
    parser.add_argument("--min-chars", type=int, default=30, help="Minimum utterance length.")
    parser.add_argument("--max-chars", type=int, default=320, help="Maximum utterance length.")
    parser.add_argument("--min-words", type=int, default=8, help="Minimum word count per utterance.")
    parser.add_argument("--output", type=str, default=str(DEFAULT_OUTPUT_PATH), help="Output JSON path.")
    parser.add_argument("--dry-run", action="store_true", help="Print preview without writing file.")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    raise SystemExit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
