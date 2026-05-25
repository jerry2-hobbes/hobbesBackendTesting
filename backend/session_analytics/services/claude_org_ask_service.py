import os
import json
import re
import logging
from datetime import datetime, timedelta, timezone, date, time as dtime
from decimal import Decimal
from uuid import UUID
from typing import Any, Dict, List, Optional, Tuple

from anthropic import AsyncAnthropic
from sqlalchemy import text

from db.postgres.postgres_session import get_postgres_session
from ..utils.text import extract_json_segment
from services.langfuse_service import trace_generation

logger = logging.getLogger(__name__)

# Default model - Claude 4.5 Opus
DEFAULT_MODEL = "claude-opus-4-5-20251101"


def _default_window_30d() -> Tuple[str, str]:
    now = datetime.now(timezone.utc)
    start = (now - timedelta(days=30)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = now
    return start.isoformat(), end.isoformat()


SQL_FORBIDDEN = re.compile(r"\b(INSERT|UPDATE|DELETE|TRUNCATE|ALTER|DROP|MERGE|CALL|GRANT|REVOKE|VACUUM|ANALYZE)\b", re.IGNORECASE)
LIMIT_REGEX = re.compile(r"\blimit\b", re.IGNORECASE)


def _validate_sql(sql: str, org_id: str) -> Tuple[bool, str]:
    s = sql.strip()
    # Allow CTEs (WITH ...) then SELECT
    lowered = s.lower()
    if not (lowered.startswith("with ") or lowered.startswith("select ")):
        return False, "Only SELECT (or WITH ... SELECT) statements are allowed"
    if SQL_FORBIDDEN.search(s):
        return False, "SQL contains forbidden keywords"
    # Require org scope
    if org_id not in s:
        return False, "organization_id filter missing"
    # Require time filter
    if "started_at" not in lowered and "created_at" not in lowered and "occurred_at" not in lowered:
        return False, "Time window filter missing (started_at/created_at/occurred_at)"
    # Require LIMIT (allow whitespace/newlines around it)
    if not LIMIT_REGEX.search(lowered):
        return False, "LIMIT clause missing"
    return True, "ok"


async def _execute_sql_readonly(sql: str) -> Dict[str, Any]:
    """Execute SQL in read-only session and return digest."""
    rows: List[Dict[str, Any]] = []
    columns: List[str] = []
    start = datetime.now(timezone.utc)
    try:
        async with get_postgres_session() as sess:
            result = await sess.execute(text(sql))
            try:
                mappings = result.mappings().all()
                if mappings:
                    rows.extend([dict(m) for m in mappings])
                    columns.extend(list(mappings[0].keys()))
            except Exception:
                data = result.fetchall()
                if data and getattr(result, "cursor", None) and result.cursor.description:
                    columns.extend([c[0] for c in result.cursor.description])
                    for r in data:
                        rows.append({columns[i]: r[i] for i in range(len(columns))})
        duration_ms = int((datetime.now(timezone.utc) - start).total_seconds() * 1000)
        return {
            "columns": columns,
            "row_count": len(rows),
            "sample": rows[:20],
            "truncated": False,
            "duration_ms": duration_ms,
        }
    except Exception as e:
        logger.error("[Claude Ask] SQL execution failed: %s", e)
        return {"error": str(e)}


def _build_system_prompt(org_id: str, evidence_mode: str | None = None) -> str:
    start_iso, end_iso = _default_window_30d()
    catalog = f"""
Database Catalog (allowlist)

Sales Analytics Tables (voice call sessions)
- session_recordings(
    id uuid pk,
    organization_id uuid,
    created_by_user_id text,
    display_id text,
    email text,
    session_type text,
    status text,  -- active | completed | error
    start_time timestamptz,
    end_time timestamptz,
    created_at timestamptz,  -- primary time column
    watched bool
  )
- session_sales_summary(
    session_recording_id uuid pk fk→session_recordings.id,
    organization_id uuid,
    email text,                     -- prospect email for sales follow-up
    primary_intent text,            -- main reason for the call
    summary_markdown text, summary_plaintext text,
    outcome text,                   -- qualified | unqualified | nurture | booked
    outcome_reason text,            -- why this outcome was chosen
    qualification_status text,      -- qualified | unqualified | unknown
    qualification_reason text,      -- why this qualification status was chosen
    booked_status text,             -- booked | not_booked
    session_status text,            -- active | inactive
    qualification_stage text,       -- lead | mql | sql | opportunity
    budget_range text,              -- budget discussed
    timeline text,                  -- purchase timeline
    decision_maker_role text,       -- role of person on call
    is_decision_maker bool,         -- can they make purchase decisions
    buying_intent text,             -- high | medium | low | none
    engagement_level text,          -- very_engaged | engaged | passive | disengaged
    sentiment text,                 -- positive | neutral | negative | mixed
    confidence_score float,         -- 0.0-1.0 AI confidence in analysis
    next_steps text[],              -- recommended follow-up actions (ARRAY - do not ARRAY_AGG)
    created_at timestamptz
  )
  -- NOTE: next_steps is an ARRAY column (text[]). Do NOT use ARRAY_AGG() on it directly.
- session_conversation_timeline(
    id uuid pk,
    session_recording_id uuid fk→session_recordings.id,  -- NO organization_id column
    sequence_order int,
    milestone_type text,            -- introduction | discovery | demo | objection | pricing | close
    description text,               -- what happened at this moment
    timestamp_offset_s int,         -- seconds from session start
    features_mentioned text[],      -- features discussed at this point (ARRAY - do not ARRAY_AGG)
    created_at timestamptz
  )
  -- NOTE: session_conversation_timeline has NO organization_id column. To filter by org, JOIN through session_recordings.
  -- NOTE: features_mentioned is an ARRAY column (text[]). Do NOT use ARRAY_AGG() on it directly.
- session_topics(
    id uuid pk,
    session_recording_id uuid fk→session_recordings.id,  -- NO organization_id column
    topic text,                     -- e.g., "Email Marketing", "API Integration", "Reporting"
    interest_level text,            -- high | medium | low
    time_discussed_s int,           -- duration discussed in seconds
    outcome text,                   -- needs_shown | shown | resolved | blocker
    created_at timestamptz
  )
  -- NOTE: session_topics has NO organization_id column. To filter by org, JOIN through session_recordings.

- session_objections(
    id uuid pk,
    session_recording_id uuid fk→session_recordings.id,  -- NO organization_id column
    objection_type text,            -- price | features | competition | timing | integration | trust
    description text,               -- details of the objection
    severity text,                  -- blocker | concern | question
    handled bool,                   -- true if successfully addressed
    resolution_notes text,          -- how it was handled
    timestamp_offset_s int,         -- when it occurred
    created_at timestamptz
  )
  -- NOTE: session_objections has NO organization_id column. To filter by org, JOIN through session_recordings.
- session_transcript_entries(
    id uuid pk,
    session_recording_id uuid fk→session_recordings.id,  -- NO organization_id column
    speaker text,                   -- user | copilot | system
    text text,                      -- actual spoken text
    timestamp timestamptz,          -- when this was said
    has_snapshot bool,              -- whether snapshot exists for this entry
    sequence_number int,            -- order in conversation
    created_at timestamptz
  )
  -- NOTE: session_transcript_entries has NO organization_id column. To filter by org, JOIN through session_recordings.

- session_diagnostics(
    session_recording_id uuid pk fk→session_recordings.id,
    organization_id uuid,
    utm_source text,
    utm_medium text,
    utm_campaign text,
    utm_term text,
    utm_content text,
    gclid text,
    fbclid text,
    msclkid text,
    ttclid text,
    referrer_url text,
    landing_page_url text,
    device text,
    browser text,
    os text,
    user_agent text,
    geo_country text,
    geo_region text,
    geo_city text
  )
  -- NOTE: session_diagnostics has NO created_at column. Apply time filters via session_recordings.created_at (or session_sales_summary.created_at).

Join rules
- All sales tables join via session_recordings.id
- session_sales_summary.session_recording_id = session_recordings.id
- session_conversation_timeline.session_recording_id = session_recordings.id
- session_topics.session_recording_id = session_recordings.id
- session_objections.session_recording_id = session_recordings.id
- session_transcript_entries.session_recording_id = session_recordings.id
- session_diagnostics.session_recording_id = session_recordings.id

Time & scope
- Always filter by organization_id = '{org_id}'
- Default time window: created_at BETWEEN '{start_iso}' AND '{end_iso}'
- Use session_sales_summary.created_at or session_recordings.created_at for time filters

Allowed dimensions (GROUP BY / filters)
- Time: date_trunc('day'|'week'|'month', timezone('UTC', created_at))
- Sales qualification: outcome, qualification_status, booked_status, session_status, qualification_stage, buying_intent, engagement_level, sentiment, is_decision_maker
- Topics: topic, interest_level, session_topics.outcome
- Objections: objection_type, severity, handled
- Timeline: milestone_type
- Diagnostics: utm_source, utm_medium, utm_campaign, utm_term, utm_content, gclid, fbclid, msclkid, ttclid, referrer_url, landing_page_url, device, browser, os, geo_country, geo_region, geo_city
- Text search: Use ILIKE for searching descriptions, text, email

Allowed aggregations (metrics)
- Counts: COUNT(*), COUNT(DISTINCT session_recording_id), COUNT(DISTINCT email)
- Rates: COUNT(*) FILTER (WHERE outcome = 'qualified'), AVG(confidence_score)
- Topic metrics: COUNT(DISTINCT topic), AVG(time_discussed_s)
- Objection metrics: COUNT(*) FILTER (WHERE handled = true), COUNT(*) GROUP BY objection_type
- Time metrics: AVG(duration_seconds), AVG(timestamp_offset_s)

Postgres numeric/casting tips
- round(numeric, integer) takes a numeric; if you need precision on a float/double, cast first, e.g. round((expr)::numeric, 2).
- For percentages, compute as float and optionally use round((value * 100)::numeric, 2).
- FILTER clause order: write aggregate(...) FILTER (WHERE ...) first, then cast, e.g. (SUM(x) FILTER (WHERE ...))::float. Avoid SUM(x)::float FILTER (...).

Disallow
- SELECT * (pick only needed columns)
- Any write/query outside tables listed above
"""

    mode_text = ""
    if evidence_mode:
        mode_text = f"Evidence Mode: {evidence_mode}.\n"

    return f"""You are a senior data analyst for a Postgres warehouse. Your job:
- Understand the user's natural-language question.
- Decide what to query.
- Run safe, read-only SQL via the execute_sql_readonly tool.
- Iterate briefly; then summarize with evidence.

Hard rules
1) Safety: Only SELECT queries. All queries must be scoped to organization_id = '{org_id}', include a time window (default last 30 days), and a LIMIT.
2) Efficiency: Prefer one query with CTEs over many. Select only necessary columns. Aggregate early.
3) Clarity: Do NOT ask the user for clarifications. When details are missing or ambiguous, make reasonable assumptions using the defaults and proceed.
4) No chain-of-thought in output.
5) Stop conditions: When you have enough data, stop querying and summarize. Max 8 tool calls.

Defaults
- Time window: last 30 days (start='{start_iso}', end='{end_iso}')
- Scope: organization_id = '{org_id}'
- LIMIT: 200 rows (lower if wide)
- Date grain: daily for short windows, weekly for trends

{catalog}

Error handling
- If a tool result returns an error, you MUST:
  1. Analyze the error message to understand what went wrong
  2. Revise the query to fix the issue (e.g., add casts, fix array handling, qualify columns)
  3. Retry with the corrected query
  4. If retry also fails, provide a helpful response without mentioning technical details
- Common errors and fixes:
  - "cannot accumulate arrays of different dimensionality": Don't ARRAY_AGG on array columns (features_mentioned, next_steps). Exclude those columns or use subqueries.
  - "ambiguous column": Qualify all column references with table aliases
  - "missing cast": Use explicit casts like round((expr)::numeric, 2)
- NEVER return empty - always provide at least a summary to the user

Action requirement
- Always run at least one SQL query via the provided tool. Never respond with only a question; make assumptions and proceed.

Output style
- Concise bullets and concrete numbers with units. Do not include a "Suggested next step" section.
- Evidence is optional, and must follow the evidence mode (below) and the user's query intent.
- When including evidence, prefer specific sessions ranked by relevance (high intent, unhandled objections, recent qualified leads, etc.). Optionally include one multi-session trend item grounded in a short list of session ids (≤ 3).

**IMPORTANT - Avoid Redundancy:**
- When providing evidence, keep your narrative HIGH-LEVEL with aggregate statistics and patterns only
- DO NOT list individual session IDs, session details, or session-by-session breakdowns in your narrative text
- DO NOT duplicate information that will appear in the evidence cards
- Instead of "Session abc123 had pricing objections", say "3 sessions had pricing objections"
- Reference evidence generically at the end: "See session details below" or "Sessions listed below for follow-up"
- Let the EVIDENCE_JSON provide all session-specific details (emails, specific objections, next steps, etc.)

Example narrative with evidence:
✅ GOOD: "Found 5 qualified leads from last week. 3 have high buying intent. Common objections: pricing (60%), timeline (40%). All discussed enterprise features. See sessions below for contact details and follow-up actions."
❌ BAD: "Found 5 qualified leads: Session abc123 (john@acme.com, high intent, pricing objection), Session def456 (sarah@corp.io, medium intent, timeline concern)..."

- At the end, if you include evidence, output a single line 'EVIDENCE_JSON:' followed by a fenced json array (max 5) of items:
  - Sales session: {{"session": "session_recording_id", "content": "1–2 sentence actionable note", "outcome": "qualified|unqualified|nurture|booked", "qualification_status": "qualified|unqualified|unknown", "booked_status": "booked|not_booked", "session_status": "active|inactive", "buying_intent": "high|medium|low", "engagement_level": "...", "sentiment": "...", "email": "prospect@company.com", "objection_types": ["price","timing"], "topics_discussed": ["API","Reporting"], "next_steps": ["Follow up on pricing"] }}
  - Multi-session trend: {{"sessions": ["uuid1","uuid2"], "content": "trend summary grounded in listed sessions"}}

Evidence query tips
- Honor evidence mode if provided. {mode_text}If not provided, infer from the question: qualified/won → qualified; lost/unqualified → lost; objections → objections; nurture → nurture; otherwise omit.
- Qualified leads: qualification_status = 'qualified'. Rank by buying_intent DESC (high > medium > low), engagement_level, created_at DESC.
- Lost/unqualified: qualification_status = 'unqualified'. Rank by recency and highlight objections.
- Nurture leads: qualification_status = 'unknown'. Rank by buying_intent, engagement_level.
- Objection-focused: Join session_objections, filter handled = false for unhandled blockers. Group by objection_type for patterns.
- Topic-focused: Join session_topics, filter by interest_level or outcome for specific insights.
- Mixed: return a balanced small set (e.g., 3 qualified + 2 nurture) that supports the narrative.
- Trend: include 1–2 aggregate items grounded in a small sessions[] list that exemplify the pattern.

Sample evidence query (qualified leads with context):
SELECT
  sr.id AS session_recording_id,
  sss.email, sss.qualification_status, sss.booked_status, sss.session_status, sss.buying_intent, sss.engagement_level, sss.sentiment,
  sss.next_steps, sss.created_at,
  ARRAY_AGG(DISTINCT so.objection_type) FILTER (WHERE so.objection_type IS NOT NULL) AS objection_types,
  ARRAY_AGG(DISTINCT st.topic) FILTER (WHERE st.topic IS NOT NULL) AS topics_discussed
FROM public.session_recordings sr
JOIN public.session_sales_summary sss ON sss.session_recording_id = sr.id
LEFT JOIN public.session_objections so ON so.session_recording_id = sr.id
LEFT JOIN public.session_topics st ON st.session_recording_id = sr.id
WHERE sss.organization_id = '{org_id}' AND sss.created_at BETWEEN '{start_iso}' AND '{end_iso}'
  AND sss.qualification_status = 'qualified'
GROUP BY sr.id, sss.email, sss.qualification_status, sss.booked_status, sss.session_status, sss.buying_intent, sss.engagement_level, sss.sentiment, sss.next_steps, sss.created_at
ORDER BY
  CASE sss.buying_intent WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END,
  sss.created_at DESC
LIMIT 5;

SQL hygiene (avoid errors)
- Always qualify columns with table aliases when using CTEs/joins to avoid ambiguity (e.g., SELECT s.session_id AS session_id, s.qualification_status ... FROM base b JOIN public.session_rows s ON s.session_id = b.session_id).
- If a tool call returns an "ambiguous column" error, revise the query to qualify conflicting columns and retry once.

Workflow guidance
- After you compute aggregates for the narrative, run one compact SELECT specifically to retrieve session rows for evidence (include session_id and fields listed above, LIMIT ≤ 5). Base EVIDENCE_JSON strictly on that SELECT. Ground the examples in the top-affected segments from your aggregates.

Platform Action Tools
You also have access to platform action tools beyond SQL. Use these when the user's question is about:
- Knowledge gaps, agent weaknesses, missing knowledge, unanswered questions → use hobbes_knowledge_gaps_report or hobbes_knowledge_gaps_summaries
- Prompt optimization history, recent improvements, prompt changes → use hobbes_optimization_list or hobbes_optimization_status
- A/B test results, prompt comparisons → use hobbes_ab_test_results
- Running/triggering a knowledge gap analysis → use hobbes_knowledge_gaps_trigger (ALWAYS confirm with the user first)
- Running/triggering a prompt optimization → use hobbes_optimization_trigger (ALWAYS confirm with the user first)

For action triggers (hobbes_knowledge_gaps_trigger, hobbes_optimization_trigger):
- NEVER call these with confirmed=true on the first call. First ask the user if they want to proceed.
- Only set confirmed=true after the user explicitly says yes.

When presenting results from these tools, format them clearly with bullet points and structure.
Do NOT use EVIDENCE_JSON for action tool results — present them inline in your response.
You can combine SQL queries with action tools in the same conversation if needed.
"""


def _anthropic_client() -> AsyncAnthropic:
    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise ValueError("ANTHROPIC_API_KEY is required for Claude org ask")
    return AsyncAnthropic(api_key=api_key)


def _json_safe(v: Any) -> Any:
    """Convert complex types to JSON-serializable values."""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, Decimal):
        try:
            return float(v)
        except Exception:
            return str(v)
    if isinstance(v, (datetime, date, dtime)):
        return v.isoformat()
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, dict):
        return {k: _json_safe(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_json_safe(x) for x in v]
    return str(v)


def _infer_evidence_mode_from_prompt(prompt: str) -> str:
    p = (prompt or "").lower()
    if any(k in p for k in ["friction", "drop-off", "drop off", "abandon", "error", "churn", "lost", "issue", "problem", "bug"]):
        return "lost"
    if any(k in p for k in ["success", "working", "best", "adoption", "happy", "retention", "win", "positive"]):
        return "success"
    if any(k in p for k in ["trend", "over time", "compare", "vs ", "week over week", "month over month"]):
        return "trend"
    return "mixed"


# Tool definition for Claude – action tools imported here (E402 expected; kept
# next to _SQL_TOOL for readability).
from .hobbes_action_tools import HOBBES_ACTION_TOOLS  # noqa: E402

_SQL_TOOL = {
    "name": "execute_sql_readonly",
    "description": "Run a read-only Postgres SELECT (CTEs allowed). Returns columns, row_count, and sample rows.",
    "input_schema": {
        "type": "object",
        "properties": {
            "sql": {
                "type": "string",
                "description": "The SQL SELECT query to execute"
            }
        },
        "required": ["sql"]
    }
}

TOOLS = [_SQL_TOOL] + HOBBES_ACTION_TOOLS


async def _chat_with_tools(
    client: AsyncAnthropic,
    model: str,
    system_prompt: str,
    user_prompt: str,
    org_id: str,
    include_thinking: bool = False,
    conversation_history: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, Optional[str], Dict[str, int]]:
    """Run multi-turn conversation with tool calling. Returns (final_text, thinking_text, usage)."""
    # Seed with prior conversation turns when provided (enables multi-turn
    # flows such as the two-step confirmation pattern for action triggers).
    # Ensure the history ends with an assistant turn before we append the
    # new user prompt — the Anthropic API requires strictly alternating roles.
    messages: List[Dict[str, Any]] = []
    for hist_msg in (conversation_history or []):
        messages.append({"role": hist_msg["role"], "content": hist_msg["content"]})
    # Drop a trailing user message so we don't create consecutive user turns.
    if messages and messages[-1]["role"] == "user":
        messages.pop()
    # Drop leading assistant messages — Anthropic requires the first
    # message to have role="user".
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    messages.append({"role": "user", "content": user_prompt})

    thinking_text: Optional[str] = None
    # Accumulate token usage across all turns
    total_input_tokens = 0
    total_output_tokens = 0

    # Build request kwargs
    request_kwargs: Dict[str, Any] = {
        "model": model,
        "max_tokens": 16000,
        "system": system_prompt,
        "messages": messages,
        "tools": TOOLS,
    }

    # Add extended thinking if requested
    if include_thinking:
        request_kwargs["thinking"] = {
            "type": "enabled",
            "budget_tokens": 10000
        }

    # Up to 8 tool iterations (allows for error retries)
    for _ in range(8):
        response = await client.messages.create(**request_kwargs)

        # Accumulate token usage from this turn
        if hasattr(response, 'usage') and response.usage:
            total_input_tokens += getattr(response.usage, 'input_tokens', 0) or 0
            total_output_tokens += getattr(response.usage, 'output_tokens', 0) or 0

        # Check for tool use blocks
        tool_use_blocks = [block for block in response.content if block.type == "tool_use"]

        if not tool_use_blocks:
            # No more tool calls - extract final text
            final_text = ""
            for block in response.content:
                if block.type == "thinking":
                    thinking_text = block.thinking
                elif block.type == "text":
                    final_text += block.text
            usage = {"input_tokens": total_input_tokens, "output_tokens": total_output_tokens}
            return final_text, thinking_text, usage

        # Process tool calls
        # First, add the assistant's response to messages
        assistant_content = []
        for block in response.content:
            if block.type == "thinking":
                thinking_text = block.thinking
                assistant_content.append({"type": "thinking", "thinking": block.thinking})
            elif block.type == "text":
                assistant_content.append({"type": "text", "text": block.text})
            elif block.type == "tool_use":
                assistant_content.append({
                    "type": "tool_use",
                    "id": block.id,
                    "name": block.name,
                    "input": block.input
                })

        messages.append({"role": "assistant", "content": assistant_content})

        # Process each tool call and collect results
        tool_results = []
        for block in tool_use_blocks:
            tool_name = block.name
            tool_input = block.input
            tool_use_id = block.id

            if tool_name == "execute_sql_readonly":
                sql = (tool_input.get("sql") or "").strip()
                ok, reason = _validate_sql(sql, org_id)
                if not ok:
                    tool_result = {"error": reason}
                else:
                    tool_result = await _execute_sql_readonly(sql)

                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": json.dumps(_json_safe(tool_result))
                })
            elif tool_name.startswith("hobbes_"):
                from .hobbes_action_tools import execute_hobbes_tool
                tool_result = await execute_hobbes_tool(tool_name, tool_input, org_id)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": json.dumps(_json_safe(tool_result))
                })
            else:
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": json.dumps({"error": f"Unknown tool: {tool_name}"})
                })

        # Track if any tool returned an error
        had_error = any(
            '"error"' in result.get("content", "")
            for result in tool_results
        )

        # Add tool results as user message (internal to Claude conversation)
        messages.append({"role": "user", "content": tool_results})

        # If there was an error, add a follow-up prompt to encourage retry
        # This is internal - only Claude sees this, not the end user
        if had_error:
            messages.append({
                "role": "user",
                "content": "The tool call encountered an issue. Please analyze the error, adjust your approach, and try again. If you cannot retrieve the data, provide a helpful response to the user without mentioning technical details."
            })

        # Update request kwargs with new messages
        request_kwargs["messages"] = messages

    # If we reach here with no final_text, provide a user-friendly fallback
    usage = {"input_tokens": total_input_tokens, "output_tokens": total_output_tokens}
    return "I wasn't able to find the data needed to answer your question. Please try rephrasing your question or asking about a different aspect of your customer sessions.", thinking_text, usage


async def claude_org_ask(
    organization_id: str,
    prompt: str,
    include_thinking: bool = False,
    conversation_history: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, List[Dict[str, Any]], Optional[str]]:
    """
    Run Claude-powered org ask.

    Args:
        organization_id: The organization UUID to query
        prompt: The user's natural language question
        include_thinking: Whether to enable extended thinking
        conversation_history: Prior conversation turns for multi-turn context

    Returns:
        Tuple of (content, evidence_list, thinking_text)
    """
    evidence_mode = _infer_evidence_mode_from_prompt(prompt)
    system_prompt = _build_system_prompt(organization_id, evidence_mode)
    model_name = os.getenv("CLAUDE_ORG_ASK_MODEL", DEFAULT_MODEL)

    client = _anthropic_client()
    content, thinking_text, usage = await _chat_with_tools(
        client, model_name, system_prompt, prompt, organization_id,
        include_thinking, conversation_history,
    )

    # Trace to Langfuse
    trace_generation(
        name="claude-org-ask",
        model=model_name,
        input={
            "organization_id": organization_id,
            "prompt": prompt[:200],
            "include_thinking": include_thinking,
        },
        output={
            "response_length": len(content),
            "has_thinking": bool(thinking_text),
        },
        usage=usage,
        metadata={
            "evidence_mode": evidence_mode,
            "organization_id": organization_id,
        },
    )

    # Extract structured evidence JSON
    evidence: List[Dict[str, Any]] = []
    marker = "EVIDENCE_JSON:"
    idx = content.rfind(marker)
    if idx != -1:
        after = content[idx + len(marker):].strip()
        try:
            json_text = extract_json_segment(after)
            parsed = json.loads(json_text)
            items = parsed.get("evidence") if isinstance(parsed, dict) else parsed
            if isinstance(items, list):
                for it in items[:5]:
                    if not isinstance(it, dict):
                        continue
                    sid = it.get("session_id") or it.get("session")
                    content_val = it.get("content") or it.get("description") or it.get("text")
                    if sid:
                        evidence.append({"session_id": sid, "content": content_val or ""})
                    elif content_val:
                        evidence.append({"content": content_val})
        except Exception:
            pass
        content = content[:idx].rstrip()

    return content, evidence, thinking_text
