# Browser Agent Architecture (Current vs. Proposed)

This document summarizes the current browser agent architecture, key issues, and a proposed revision to improve reliability, modularity, and observability.

## Current Architecture

- Core agent: `backend/browser_agent/agent.py`
  - Orchestrates the loop, selects provider (`gemini` or `claude`), tracks token usage, and forwards tool calls.
  - Embeds provider-specific message formats and model invocation logic.
- Provider tools
  - Gemini tool schemas: `backend/browser_agent/gemini_tools.py` (0–1000 normalized coordinates)
  - Claude tool schemas: `backend/browser_agent/claude_tools.py` (pixel coordinates)
- Action execution: `backend/browser_agent/action_handler.py`
  - Normalizes coordinates; maps tool call → `Computer` methods.
- Response handling: `backend/browser_agent/response_handler.py`
  - Parses model outputs, displays reasoning/tool calls, sends results (screenshots/URL) back into conversation, cleans old screenshots.
- Environment abstraction: `backend/browser_agent/computers/computer.py`
  - `Computer` ABC with actions: click/hover/type/scroll/navigate/etc.
  - Implementation: `BrowserbaseComputer` using Playwright over CDP (`computers/browserbase/browserbase.py`).
- Service layer & API
  - FastAPI router: `backend/browser_agent/router.py`
  - Orchestrator: `backend/services/browser_research_service.py` (creates a job, runs the agent with Browserbase, uploads results to Supabase).
- Related: `backend/kernel_automation` exposes Kernel cloud browser endpoints, separate from the agent above.

## Issues Identified

- Event-loop blocking risks
  - `browserbase.sessions.create(...)` and Supabase client calls appear synchronous and may block the asyncio loop.
  - Kernel automation endpoints likely make network-bound calls synchronously.
- Limited safeguards in agent loop
  - No max iteration guard → potential infinite loops when models keep calling tools.
- Inconsistent scrolling semantics
  - `scroll_document`: maps left/right to Home/End (vertical semantics), not horizontal scroll.
- Key combination handling
  - Modifier casing lowered (e.g., `control`) may not match Playwright’s expected `Control+Shift+X` casing, causing flaky behavior.
- Provider coupling
  - `BrowserAgent` embeds provider-specific logic, message history, and tool plumbing. Hard to add new providers or test in isolation.
- Memory growth
  - Screenshots are cleaned, but text history grows without bound (Gemini/Claude). No cap on conversation length.
- Weak failure handling
  - Hard sleeps in actions; navigation waits don’t use robust wait conditions.
  - `_start_or_restart_session` recreates sessions synchronously and may be expensive without backoff.
- Observability gaps
  - No structured events for each tool call/result; limited metrics beyond token counts.
- Security & policy
  - No allowlist/denylist for navigation domains, and no robots.txt honoring. Potential data exfiltration or off-site drift.
- Results shape
  - Final reasoning is stored largely as free text; limited structure for downstream use.
- Duplication
  - Separate Kernel automation path duplicates scraping logic rather than plugging into the `Computer` abstraction.

## Proposed Architecture

1) Provider Adapter Layer
   - `ProviderAdapter` interface: start_turn, parse_tool_calls, make_call, build_tool_responses, compact_history.
   - Implementations: `GeminiAdapter`, `ClaudeAdapter`. This removes provider logic from `BrowserAgent`.

2) Tool Registry + Action Router
   - Central `ToolRegistry` that declares tool schemas (once) and maps to `Action` handlers.
   - Normalize inputs at the adapter boundary. Internally use pixels to avoid mixed coordinate systems.

3) Environment Abstraction
   - Keep `Computer` ABC. Add `KernelComputer` implementation to reuse the same agent loop with Kernel.
   - Introduce `Waiter` utilities for robust waits (network idle, selector visible) instead of sleeps.

4) Agent Orchestrator
   - `AgentState` (messages, step_count, tool_budget, job_id, timestamps).
   - Max iteration/timeout guard; cancellation support.
   - Domain policy (allowlist/denylist) and robots.txt policy hooks per job.

5) Observability & Storage
   - Structured event log per step: request, reasoning, tool calls, results (with screenshot handle not bytes), errors, timings.
   - Metrics: tool error rate, iteration count, step latency, navigation failures, token usage.
   - Persist resumable state for jobs; controlled compaction of history per provider.

6) Results Extraction
   - Dedicated extractor to transform final context into typed objects (pages, workflows, UI elements, glossary, issues), not just free text.
   - Optionally store HTML snapshots or DOM summaries when allowed.

7) Runtime Safety
   - Preflight validation of env vars per provider/computer.
   - Rate limiting, backoff, and circuit-breaker for session restarts.
   - Configurable domain constraints and screenshot redaction (PII/hostnames).

## Migration Plan (Incremental)

- Phase 1 (Stability):
  - Add max-iteration guard, fix scrolling semantics and key combo casing, preflight env validation.
  - Replace hard sleeps with basic waits where feasible; cap message history length.

- Phase 2 (Modularity):
  - Introduce `ProviderAdapter` and refactor `BrowserAgent` accordingly.
  - Add `KernelComputer` implementation; remove duplication in `kernel_automation` by routing through `Computer`.
  - Implement `ToolRegistry` and unify coordinate normalization (adapters handle translation from provider schema to pixels).

- Phase 3 (Observability & Policy):
  - Structured step event logging; metrics and tracing.
  - Add domain allowlist/denylist and robots.txt handling.

- Phase 4 (Results & Resilience):
  - Typed extractors for pages/workflows/glossary; optional DOM snapshots.
  - Session restart backoff and circuit-breakers; resumable jobs.

## Quick Wins Implemented Now

- Max-iteration guard in agent loop (env `BROWSER_AGENT_MAX_STEPS`, default 30).
- Fix `scroll_document` to perform actual horizontal/vertical scrolls.
- Fix key-combination casing for Playwright.
- Preflight env validation for Browserbase and provider API keys before running a job.

These reduce runaway loops, improve control fidelity, and fail fast with clear errors.

