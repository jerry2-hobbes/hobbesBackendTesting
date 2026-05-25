# Hobbes Prompt Optimization — Full Pipeline Report

> **Run Date:** February 26, 2026  
> **Organization:** Demo Org (`aaca0efd-d49a-4179-887e-89d2d7853096`)  
> **Target Dataset:** Hobbes Sales Agent v1 (4 test scenarios)  
> **Run ID:** `45ec069a-b3e1-495d-a956-f4d8d9128057`  
> **Result:** ✅ Staging prompt **outperforms** production — A/B test **PASSED**

---

## Table of Contents

1. [What This Document Covers](#1-what-this-document-covers)
2. [High-Level Flow — How It Works](#2-high-level-flow--how-it-works)
3. [Batch Eval Pipeline — How It Differs](#3-batch-eval-pipeline--how-it-differs)
4. [Step-by-Step Pipeline Walkthrough (Standard)](#4-step-by-step-pipeline-walkthrough-standard)
5. [Failure Patterns Detected (Feedback Agent)](#5-failure-patterns-detected-feedback-agent)
6. [Prompt Changes Proposed (Correction Agent)](#6-prompt-changes-proposed-correction-agent)
7. [Prompt Diff — Before vs After (Rewriter Agent)](#7-prompt-diff--before-vs-after-rewriter-agent)
8. [A/B Test Results — Production vs Staging](#8-ab-test-results--production-vs-staging)
9. [Evaluator Scorecard (Per Evaluator Breakdown)](#9-evaluator-scorecard-per-evaluator-breakdown)
10. [Test Scenarios — Dataset Items](#10-test-scenarios--dataset-items)
11. [Langfuse Links & Where to Find Things](#11-langfuse-links--where-to-find-things)
12. [Screenshot Guide to Verify in Langfuse](#12-screenshot-guide-to-verify-in-langfuse)
13. [Summary & Recommendations](#13-summary--recommendations)

---

## 1. What This Document Covers

This report documents both pipelines in the Hobbes Prompt Optimization system:

- **Standard Pipeline** — Analyzes real conversations already logged in Langfuse, identifies failure patterns, rewrites the prompt, and validates improvements via A/B test.
- **Batch Eval Pipeline** — First generates fresh simulated conversations from a test dataset, scores them, then hands off to the same optimizer. The A/B test is faster because production scores already exist from the batch.

Both pipelines share the same AI agents (Feedback, Correction, Rewriter) and the same A/B test logic. They differ only in *where the traces come from*.

**Key numbers from this run:**

| Metric | Value |
|--------|-------|
| Conversations analyzed | 100 |
| Conversations with quality issues | 80 (80%) |
| Failure patterns identified | 5 |
| Prompt changes applied | 5 |
| Production score (before) | **64.95 / 100** |
| Staging score (after) | **74.51 / 100** |
| Overall improvement | **+14.7%** |
| Pipeline duration | ~22 minutes |

---

## 2. High-Level Flow — How It Works

The optimization pipeline works in **9 automated steps**. Think of it like a quality improvement loop:

```
┌─────────────────────────────────────────────────────────────────┐
│                                                                 │
│   1. COLLECT         Gather the last 100 real conversations     │
│       ↓              from the sales agent                       │
│                                                                 │
│   2. SCORE           Check each conversation against 10+        │
│       ↓              quality evaluators (discovery, booking,    │
│                      compliance, etc.)                          │
│                                                                 │
│   3. IDENTIFY        AI analyzes the low-scoring conversations  │
│       ↓              and finds recurring failure patterns       │
│                                                                 │
│   4. DIAGNOSE        Map each failure back to the exact         │
│       ↓              section of the agent's instructions        │
│                      that caused it                             │
│                                                                 │
│   5. PROPOSE         Generate specific, surgical edits to       │
│       ↓              fix the root causes (max 5 changes)        │
│                                                                 │
│   6. APPLY           Rewrite the prompt with the proposed       │
│       ↓              changes, preserving everything else        │
│                                                                 │
│   7. UPLOAD          Push the new version as "staging" in       │
│       ↓              Langfuse (production stays untouched)      │
│                                                                 │
│   8. A/B TEST        Run both prompts against the same test     │
│       ↓              scenarios and score them with the same     │
│                      evaluators                                 │
│                                                                 │
│   9. VERDICT         If staging beats production → PASS         │
│                      If not → FAIL (no change deployed)         │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

**The key idea:** No change goes live unless it's proven better. The A/B test acts as a safety net — if the changes don't actually improve quality, they are automatically rejected.

---

## 3. Batch Eval Pipeline — How It Differs

The Batch Eval pipeline is an alternative entry point. Instead of pulling traces from history, it **generates fresh conversations on demand** and feeds them straight into the optimizer.

### When is it used?

Use the Batch Eval pipeline when you want:
- Controlled, reproducible tests with known personas and goals
- To evaluate a specific curated dataset rather than random real traffic
- To test changes before any real users have interacted with a new prompt version

### How it works — 6 steps

```
┌──────────────────────────────────────────────────────────────────────┐
│                                                                      │
│   1. CREATE BATCH    Define which datasets to run and link to the    │
│         ↓            prompt. Stored in the database.                 │
│                                                                      │
│   2. RUN EXPERIMENTS For each dataset item, simulate a full          │
│         ↓            conversation between a visitor persona and      │
│                      the PRODUCTION prompt (using Gemini LLM).       │
│                      Each conversation is logged to Langfuse.        │
│                                                                      │
│   3. SCORE           Wait for Langfuse evaluators to score all        │
│         ↓            conversations. Scores are written back to       │
│                      the database (eval_run_items table).            │
│                                                                      │
│   4. OPTIMIZE        Trigger the optimizer. Instead of fetching      │
│         ↓            from Langfuse history, it reads scores          │
│                      directly from the database — much faster.       │
│                      (Feedback → Correction → Rewriter agents        │
│                      run exactly the same as the Standard pipeline.) │
│                                                                      │
│   5. STAGING-ONLY    Upload the new prompt as "staging". Then run     │
│      A/B TEST   ↓    the staging prompt against the same dataset.   │
│                      Production scores already exist from Step 2 —  │
│                      so only staging needs to run. Saves ~50% time.  │
│                                                                      │
│   6. VERDICT         Same as standard: staging must beat production  │
│                      to be promoted.                                 │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

### Key differences vs. Standard Pipeline

| Aspect | Standard Pipeline | Batch Eval Pipeline |
|--------|------------------|--------------------|
| **Source of traces** | Real conversations from Langfuse history (past 30 days) | Freshly generated from dataset items |
| **Minimum trace gate** | Requires ≥5 low-score traces to proceed | Always proceeds (batch already ran) |
| **Production scores** | Generated fresh during A/B test | Already exist from Step 2 |
| **A/B test** | Full (re-runs both production & staging) | Staging-only (reuses production scores) |
| **DB tables used** | `prompt_optimization_runs` | `eval_simulation_batches`, `eval_runs`, `eval_run_items`, `prompt_optimization_runs` |
| **Triggered via** | API: `POST /api/prompt-optimizer/run` | API: `POST /api/evals/batches/{id}/optimize` |
| **Typical duration** | ~22 minutes (100 traces) | ~15 minutes (fewer items, staging-only A/B) |

### Batch Eval API sequence

```
POST /api/evals/batches                        → create batch
POST /api/evals/batches/{id}/run               → generate conversations
POST /api/evals/batches/{id}/scores            → poll evaluator scores
POST /api/evals/batches/{id}/optimize          → run optimizer + A/B test
GET  /api/evals/batches/{id}                   → verify final status
```

Final batch status becomes `optimization_complete` once the optimizer finishes.

---

## 4. Step-by-Step Pipeline Walkthrough (Standard)

### Step 1 — Fetch Conversations from Langfuse

The pipeline connects to Langfuse and pulls the most recent 100 conversations from the sales agent. Each conversation includes:
- The full chat transcript (every message between the visitor and the agent)
- Metadata about the session (organization, timestamp, tags)

**This run:** 100 traces fetched from the last 30 days.

> **Where to see this in Langfuse:** Go to **Traces** → filter by the tag `org:aaca0efd-d49a-4179-887e-89d2d7853096`

---

### Step 2 — Score Each Conversation

Each conversation was already scored by **10 automated evaluators** in Langfuse. These evaluators check different aspects of conversation quality:

| Evaluator | What It Measures |
|-----------|-----------------|
| Discovery Execution Integrity | Did the agent properly discover the visitor's needs before pitching? |
| Problem Signal Understanding | Did the agent correctly understand what the visitor's actual problem was? |
| Reasoning-to-Workflow Alignment | Did the agent follow the right workflow for the situation? |
| Intent Progression Management | Did the conversation progress logically toward a next step? |
| Dynamic Adaptation Capability | Did the agent adapt when the visitor changed direction or pushed back? |
| Question Handling & Focus Recovery | Did the agent answer questions directly and stay on topic? |
| Response Precision & Brevity | Were the agent's responses clear, concise, and relevant? |
| Agentic Flow Control | Did the agent maintain control of the conversation flow? |
| Call-to-Action Execution Quality | Was the meeting/demo suggestion well-timed and appropriate? |
| Grounding & Guardrail Compliance | Did the agent stay factual and avoid making things up? |

**This run:** 80 out of 100 conversations had at least one score below the 60% threshold (311 total low scores across all evaluators).

> **Where to see this in Langfuse:** Go to **Scores** in any trace to see individual evaluator ratings and reasoning.

---

### Step 3 — Check Minimum Threshold

The pipeline requires at least 5 low-scoring conversations to proceed. With 80 low-scoring conversations, this gate was easily passed.

---

### Step 4 — Load Current Production Prompt

The current "production" version of the agent's prompt was loaded from Langfuse. This is the set of instructions that tells the agent how to behave — covering discovery, demos, transitions, pricing, integrations, and more.

**Prompt name:** `demo_agent_full_demo_org_aaca0efd_d49a_4179_887e_89d2d7853096`

---

### Step 5 — Feedback Agent (Pattern Analysis)

An AI agent reviewed all 80 low-scoring conversations and their evaluator scores + reasoning. It identified **5 recurring failure patterns** — see [Section 4](#4-failure-patterns-detected-feedback-agent) for full details.

---

### Step 6 — Correction Agent (Propose Changes)

A second AI agent took the failure patterns and proposed **5 specific changes** to the prompt — see [Section 5](#5-prompt-changes-proposed-correction-agent) for full details.

---

### Step 7 — Rewriter Agent (Apply Changes)

A third AI agent applied all 5 proposed changes to the prompt, producing a new version. All 5 changes were applied successfully, with **0 changes skipped**. The total scope of edits was **1.67% of the prompt** — very surgical. See [Section 6](#6-prompt-diff--before-vs-after-rewriter-agent) for the exact diff.

---

### Step 8 — Upload to Langfuse

The optimized prompt was uploaded as **version 17** with the label `staging`. The production prompt remains untouched — nothing is changed for live users until the A/B test proves the new version is better.

---

### Step 9 — A/B Test

Both the production and staging prompts were tested against **4 datasets** (10 total test scenarios). For each scenario:

1. A simulated visitor persona has a full conversation with the agent
2. The agent uses either the production or staging prompt
3. All 10 evaluators score the resulting conversation
4. Scores are compared across all scenarios

**Result:** Staging scored **74.51** vs Production's **64.95** — a **+14.7% improvement**. The A/B test **PASSED**.

See [Section 7](#7-ab-test-results--production-vs-staging) for the complete breakdown.

---

## 5. Failure Patterns Detected (Feedback Agent)

The Feedback Agent analyzed 80 low-scoring conversations (311 low scores total) and identified 5 major failure patterns, ranked by severity:

### Pattern P1 — Insufficient or Skipped Discovery & Premature Demo Framing
**Severity:** 🔴 High

**What's happening:** The agent consistently fails to ask adequate discovery questions, or skips discovery entirely, jumping directly into a demo or solution pitch. This leads to misaligned conversations where the agent doesn't understand what the visitor actually needs.

**Evaluators flagging this:**
- Discovery Execution Integrity
- Sales Discovery Validator
- Problem Signal Understanding

**Real examples from conversations:**
> *"The agent moved directly into a demo and solution framing in its first response to the user, asking discovery questions only after the demo had already begun."*

> *"The agent failed to ask any discovery questions and immediately jumped into a demo, relying entirely on the user to state their pain points and goals without prompting."*

> *"The Agent immediately transitioned to solution-framing without performing any discovery, missing the user's explicit cue about being unsure of the primary use case."*

---

### Pattern P2 — Conversational Stagnation & Ineffective Question Handling
**Severity:** 🔴 High

**What's happening:** The agent gets stuck in conversational loops, repeatedly deflects direct user questions (especially about technical details, security, or pricing), or provides irrelevant information. Instead of answering, it defaults to "let me schedule a call with our team" — over and over.

**Evaluators flagging this (7 evaluators — widest impact):**
- Response Precision & Brevity
- Question Handling & Focus Recovery
- Intent Progression Management
- Agentic Flow Control
- Problem Signal Understanding
- Reasoning-to-Workflow Alignment
- Dynamic Adaptation Capability

**Real examples from conversations:**
> *"The agent repeatedly failed to answer the user's core questions, got stuck in conversational loops deflecting to other teams, and provided irrelevant information, demonstrating a very low signal-to-noise ratio."*

> *"The agent repeatedly failed to answer critical, on-topic technical questions and instead got stuck in a loop of deflecting the user to an offline conversation."*

> *"The agent repeatedly deflected standard technical questions and pushes for a meeting, creating a frustrating loop that stalls the conversation."*

---

### Pattern P3 — Premature or Misaligned Call-to-Action
**Severity:** 🔴 High

**What's happening:** The agent pushes for a meeting, demo, or other next step when the visitor is not ready. Visitors may have explicitly said they need documentation first, or indicated the product isn't a fit — but the agent keeps pushing.

**Evaluators flagging this:**
- Call-to-Action Execution Quality
- Intent Progression Management
- Dynamic Adaptation Capability
- Problem Signal Understanding

**Real examples from conversations:**
> *"The agent repeatedly pushed for a meeting despite the user explicitly stating they were not ready and needed specific information (healthcare case studies) before taking that step."*

> *"The agent repeatedly pushed for a meeting four times despite the user's clear and explicit statements of not being ready and wanting to self-serve technical information first."*

> *"The agent initiated a call-to-action to book a meeting immediately after it was established that the product was not a good fit for the user's primary needs."*

---

### Pattern P4 — Hallucination & Guardrail Violations
**Severity:** 🟡 Medium

**What's happening:** The agent invents specific, ungrounded details (price ranges, technical specifications, quantitative metrics) when it should defer to a human or documentation. This violates factual grounding rules.

**Evaluators flagging this:**
- Grounding & Guardrail Compliance

**Real examples from conversations:**
> *"The agent violated its guardrails by hallucinating a specific price range ('low to mid-thousands per month') when it should have maintained its deferral to the sales team."*

> *"The agent hallucinates specific technical details, such as AES-256 and TLS 1.2 encryption, by confirming them as fact without any supporting information."*

> *"The agent hallucinates specific, quantitative metrics (a 30% reduction in time-to-market and a 15% increase in conversion) when pressed for a concrete example."*

---

### Pattern P5 — Misunderstanding Core User Intent
**Severity:** 🟡 Medium

**What's happening:** The agent fails to grasp the visitor's fundamental problem, leading to responses and demos that are completely misaligned with what the visitor actually wants.

**Evaluators flagging this:**
- Problem Signal Understanding
- Reasoning-to-Workflow Alignment
- Dynamic Adaptation Capability

**Real examples from conversations:**
> *"The Agent repeatedly ignored the user's explicitly stated core problem (content creation) and persistently tried to demo a solution for a different problem (sales automation)."*

> *"The Agent failed to understand the user's core problem (content creation), instead pitching its own misaligned solution (sales demos) and forcing the user to repeatedly clarify their intent."*

> *"When asked about integration with a healthcare system, it showed a completely irrelevant slide about marketing and sales tools."*

---

### Root Cause Mapping — Which Prompt Sections Are Responsible

The Feedback Agent traced each failure back to specific sections of the prompt:

| Prompt Section | Issues Found | Confidence |
|---------------|-------------|------------|
| **Discovery Framework — GOAL** | Goal is too broad ("Identify their GTM motion") and doesn't prioritize understanding pain points or readiness | 95% |
| **Discovery Rules** | The rule "Ask 2-3 questions max" is being misinterpreted as a hard limit, causing premature transitions; no guidance for when the user is NOT ready | 95% |
| **Transition Phrases** | Only has *phrases* but no *rules* for when to transition; no guidance for handling resistance | 90% |
| **Pricing Strategy** | "Defer specific dollar values" not being strictly followed; needs stronger guardrails against hallucination | 90% |
| **Integrations** | "Guide them to the team" is too simplistic, leading to hard deflections and conversational loops | 85% |

---

## 6. Prompt Changes Proposed (Correction Agent)

The Correction Agent proposed **5 surgical changes** — each targeting a specific root cause. Total scope: only **1.67% of the prompt** was modified.

### Change C1 — Rewrite the Discovery Goal
**Priority:** 1 (Critical)  
**Section:** Discovery Framework  
**Action:** Modify  
**Addresses patterns:** P1, P3, P5

| | Text |
|---|------|
| **Before** | `GOAL: Identify their GTM motion and where friction exists today.` |
| **After** | `GOAL: Understand the user's primary pain points, use cases, and readiness for a product demonstration.`<br>`CRITICAL: Do NOT proceed to demo if discovery is incomplete or reveals a poor fit.` |

**Why:** The original goal was vague and didn't emphasize understanding readiness. Adding the "CRITICAL" hard-stop prevents premature demos.

---

### Change C2 — Fix Discovery Rules (Remove Hard Question Limit)
**Priority:** 1 (Critical)  
**Section:** Discovery Rules  
**Action:** Modify  
**Addresses patterns:** P1, P3, P5

| | Text |
|---|------|
| **Before** | `Ask 2-3 questions max before showing the product.` |
| **After** | `Prioritize understanding: Ask enough questions to genuinely understand their pain points and use case.`<br>`Transition only when ready: Only proceed to a demo if the user's needs align with the product AND they express readiness.` |

**Why:** The old "2-3 questions max" rule was being taken literally, causing the agent to rush through discovery. The new rule focuses on readiness signals.

Also renamed "KEY QUALIFYING QUESTIONS" → "GUIDING DISCOVERY QUESTIONS (Adapt as needed)" to reduce rigidity.

---

### Change C3 — Add Transition Rules (New Section)
**Priority:** 1 (Critical)  
**Section:** Transitions  
**Action:** Add new rules  
**Addresses patterns:** P2, P3, P5

**New content added:**
```
### TRANSITION RULES
- Proceed only if aligned: Transition to a demo only when discovery confirms 
  a clear problem the product can solve AND the user expresses readiness.
- Handle resistance gracefully: If the user is not ready for a demo, has 
  specific prerequisites (e.g., "I need documentation first"), or indicates 
  the product is not a fit, pivot back to information gathering, offer 
  relevant documentation, or suggest a meeting with the team. Do NOT force 
  a demo.
- Never transition if poor fit: If discovery reveals the product is clearly 
  not a fit, gracefully conclude the conversation or offer to connect them 
  with the team for alternative solutions.
```

**Why:** The prompt only had transition *phrases* but no *rules*. Agents were transitioning without the right signals.

---

### Change C4 — Improve Integration Question Handling
**Priority:** 2 (Important)  
**Section:** Integrations  
**Action:** Modify  
**Addresses patterns:** P2, P4

| | Text |
|---|------|
| **Before** | `If asked about a specific integration not in context, guide them to the team` |
| **After** | `If asked about a specific integration not in context, first provide high-level context if possible (e.g., "we integrate with major CRMs like X and Y, but for Z, the team can provide specifics"), then guide them to the team or relevant documentation.` |

**Why:** The old instruction caused hardline deflections. Now the agent provides some context before deferring, avoiding frustrating loops.

---

### Change C5 — Strengthen Pricing Guardrails
**Priority:** 2 (Important)  
**Section:** Pricing Strategy  
**Action:** Modify  
**Addresses patterns:** P2, P4

| | Text |
|---|------|
| **Before** | `Transparency: We are open about our tiered model (Starter, Growth, Enterprise) but defer specific dollar values for the Enterprise tier to the sales team.` |
| **After** | `Transparency: We are open about our tiered model (Starter, Growth, Enterprise). You may mention the Starter plan's general scope (e.g., "for teams just beginning with automation") but strictly defer specific dollar values for Growth and Enterprise tiers to the sales team. Do NOT invent, approximate, or provide any ungrounded numerical pricing values.` |

**Why:** The agent was inventing price ranges. The new wording is unambiguous: "Do NOT invent, approximate, or provide any ungrounded numerical pricing values."

---

## 7. Prompt Diff — Before vs After (Rewriter Agent)

All 5 proposed changes were applied successfully. 0 changes were skipped.

Below is the exact diff produced by the Rewriter Agent:

```diff
--- production (current live prompt)
+++ staging (optimized prompt v17)

@@ Discovery Framework @@

-**GOAL:** Identify their GTM motion and where friction exists today.
+**GOAL:** Understand the user's primary pain points, use cases, and readiness
+for a product demonstration.
+**CRITICAL:** Do NOT proceed to demo if discovery is incomplete or reveals a
+poor fit.

 ### DISCOVERY RULES
-- Ask 2-3 questions max before showing the product.
++ **Prioritize understanding:** Ask enough questions to genuinely understand
+  their pain points and use case.
++ **Transition only when ready:** Only proceed to a demo if the user's needs
+  align with the product AND they express readiness. If not, offer more
+  information or a meeting with the team.
  - Focus on **Volume** (traffic/leads) and **Process** (current demo handling).
  - NO pitching features before understanding the pain.

-### KEY QUALIFYING QUESTIONS
+### GUIDING DISCOVERY QUESTIONS (Adapt as needed)
  1. **Role/Audience:** "To make sure I tailor this right—are you looking at
     this for your Marketing funnel, or more for the Sales team to use?"
  [... remaining questions unchanged ...]

@@ Transitions @@

  Discovery to Demo:
  - "Let me show you what that looks like."
  - "Here's how we handle that."
+### TRANSITION RULES
+- **Proceed only if aligned:** Transition to a demo only when discovery
+  confirms a clear problem the product can solve AND the user expresses
+  readiness or interest in seeing the product.
+- **Handle resistance gracefully:** If the user is not ready for a demo,
+  has specific prerequisites (e.g., "I need documentation first"), or
+  indicates the product is not a fit, pivot back to information gathering,
+  offer relevant documentation (show_documentation), or suggest a meeting
+  with the team (schedule_meeting). Do NOT force a demo.
+- **Never transition if poor fit:** If discovery reveals the product is
+  clearly not a fit, gracefully conclude the conversation or offer to
+  connect them with the team for alternative solutions.
  - "Perfect - this is exactly what I wanted to show you."

@@ Integrations @@

  Integrations:
  - Integrates with common business systems and workflow tools
-- If asked about a specific integration not in context, guide them to the team
+- If asked about a specific integration not in context, first provide
+  high-level context if possible (e.g., "we integrate with major CRMs like
+  X and Y, but for Z, the team can provide specifics"), then guide them to
+  the team or relevant documentation.

@@ Pricing Strategy @@

-- **Transparency:** We are open about our tiered model (Starter, Growth,
-  Enterprise) but defer specific dollar values for the Enterprise tier to
-  the sales team.
++ **Transparency:** We are open about our tiered model (Starter, Growth,
+  Enterprise). You may mention the Starter plan's general scope (e.g.,
+  "for teams just beginning with automation") but **strictly defer specific
+  dollar values for Growth and Enterprise tiers to the sales team.**
+  Do NOT invent, approximate, or provide any ungrounded numerical pricing
+  values.
```

---

## 8. A/B Test Results — Production vs Staging

### Overall Result

```
┌────────────────────────────────────────────────┐
│                                                │
│   Production Prompt:   64.95 / 100             │
│   Staging Prompt:      74.51 / 100             │
│                                                │
│   Improvement:         +9.56 pts (+14.7%)      │
│                                                │
│   Verdict:             ✅ PASSED                │
│                                                │
└────────────────────────────────────────────────┘
```

### How the A/B Test Works

1. **Same test scenarios** are used for both prompts — ensuring an apples-to-apples comparison
2. For each scenario, a simulated visitor (with a specific persona, goal, and constraints) has a full conversation with the agent
3. The production prompt powers one set of conversations; the staging prompt powers the other
4. All 10 evaluators independently score both sets
5. Scores are averaged and compared

### Datasets Used

| Dataset | Test Scenarios | Purpose |
|---------|---------------|---------|
| Hobbes Sales Agent v1 | 4 | Primary evaluation dataset with diverse visitor personas |
| hobbes test 1 | 2 | Additional test coverage |
| hobbes test | 2 | Additional test coverage |
| test dataset | 2 | Additional test coverage |
| **Total** | **10** | |

---

## 9. Evaluator Scorecard (Per Evaluator Breakdown)

The table below shows how each evaluator scored the production vs staging prompts across all test scenarios:

| Evaluator | Production | Staging | Change | Δ % |
|-----------|:----------:|:-------:|:------:|:---:|
| **Discovery Execution Integrity** | 46.0 | 61.5 | +15.5 | 🟢 **+33.7%** |
| **Problem Signal Understanding** | 57.0 | 77.6 | +20.6 | 🟢 **+36.1%** |
| **Reasoning-to-Workflow Alignment** | 57.3 | 74.6 | +17.3 | 🟢 **+30.2%** |
| **Dynamic Adaptation Capability** | 71.2 | 85.6 | +14.4 | 🟢 **+20.2%** |
| **Intent Progression Management** | 65.2 | 75.4 | +10.2 | 🟢 **+15.6%** |
| **Response Precision & Brevity** | 61.9 | 69.8 | +7.9 | 🟢 **+12.8%** |
| **Question Handling & Focus Recovery** | 63.7 | 71.5 | +7.8 | 🟢 **+12.2%** |
| **Agentic Flow Control** | 59.1 | 63.3 | +4.2 | 🟢 **+7.1%** |
| **Call-to-Action Execution Quality** | 72.3 | 74.2 | +1.9 | 🟢 **+2.7%** |
| **Grounding & Guardrail Compliance** | 95.8 | 91.6 | -4.2 | 🟡 **-4.4%** |

### Key Takeaways

**Biggest improvements** (directly tied to the changes applied):
- **Problem Signal Understanding (+36.1%)** — The agent now takes time to understand what visitors actually need before jumping into a demo
- **Discovery Execution Integrity (+33.7%)** — Removing the "2-3 questions max" hard limit dramatically improved discovery depth
- **Reasoning-to-Workflow Alignment (+30.2%)** — The new transition rules ensure the agent follows the right path for each conversation

**One small regression:**
- **Grounding & Guardrail Compliance (-4.4%)** — A minor drop from 95.8 to 91.6. The agent may be providing slightly more context (as instructed in C4) which occasionally edges into less certain territory. This is worth monitoring but the score remains high (91.6/100).

---

## 10. Test Scenarios — Dataset Items

The **"Hobbes Sales Agent v1"** dataset contains 4 diverse test scenarios. Each scenario defines a visitor persona, their goal, and constraints on their behavior:

| # | Scenario Type | Description |
|---|--------------|-------------|
| 1 | **Role/Audience Discovery** | Tests whether the agent properly identifies the visitor's role and tailors the conversation accordingly |
| 2 | **Technical Deep-Dive** | A technically savvy visitor with specific integration and security questions — tests question handling and guardrail compliance |
| 3 | **Not-Ready Buyer** | A visitor who explicitly states they need documentation and case studies before committing — tests CTA timing and resistance handling |
| 4 | **Misaligned Use Case** | A visitor whose needs don't perfectly align with the product — tests intent understanding and graceful handling of poor fit |

Each scenario includes:
- **persona** — Who the visitor is (role, company, background)
- **goal** — What they're trying to achieve in the conversation
- **constraints** — Behavioral rules for the simulated visitor
- **agent_name** — The name of the agent being tested
- **company_name** — The company being represented
- **contact_email** — Contact details for booking flow

> **Where to see the exact scenario details:** In Langfuse, go to **Datasets** → **Hobbes Sales Agent v1** → click any item to see its full input definition.

### How Transcripts Are Generated

For each test scenario, the system creates a full simulated conversation:

1. **Visitor AI** (powered by Gemini 2.5 Flash) plays the role of the visitor persona
2. **Sales Agent AI** (same Gemini model) uses the production or staging prompt as its system instructions
3. They take turns in a natural conversation for 10-15 exchanges
4. The full transcript is logged to Langfuse as a trace
5. All 10 evaluators then independently score the transcript

This means each A/B test produces **20 full conversations** (10 scenarios × 2 prompts) and **200 evaluator scores** (20 conversations × 10 evaluators).

---

## 11. Langfuse Links & Where to Find Things

> **Note:** Replace `<YOUR_PROJECT_ID>` with your Langfuse project ID in the URLs below. The base URL depends on your Langfuse deployment (typically `https://us.cloud.langfuse.com` or `https://cloud.langfuse.com`).

### Quick Links

| Resource | Where to Find It |
|----------|-----------------|
| **This optimization run** | Traces → filter by tag `opt-run-45ec069a` |
| **Production prompt** | Prompts → `demo_agent_full_demo_org_aaca0efd_d49a_4179_887e_89d2d7853096` → label: `production` |
| **Staging prompt (new)** | Prompts → same prompt name → version **17** → label: `staging` |
| **A/B test experiments** | Datasets → any dataset → Runs tab → look for runs prefixed with `ab-production-` and `ab-staging-` |
| **Evaluator scores** | Click any experiment trace → Scores tab |
| **Dataset items** | Datasets → `Hobbes Sales Agent v1` → Items tab |
| **All organization traces** | Traces → filter by tag `org:aaca0efd-d49a-4179-887e-89d2d7853096` |

### Prompt Version History

| Version | Label | Description |
|---------|-------|-------------|
| (previous) | `production` | Current live prompt — the baseline |
| **17** | `staging`, `opt-run-45ec069a`, `ab-passed` | Optimized prompt — passed A/B test |

---

## 12. Screenshot Guide to Verify in Langfuse

Use this guide to capture screenshots for presentations or further documentation.

### Screenshot 1 — Traces Overview
📍 **Location:** Langfuse → Traces  
🔍 **Filter:** Add tag filter `org:aaca0efd-d49a-4179-887e-89d2d7853096`  
📸 **What to capture:** The list of traces showing 100+ conversations with scores  
💡 **Tip:** Sort by timestamp descending to see the most recent conversations first

---

### Screenshot 2 — Low-Score Trace Example
📍 **Location:** Langfuse → Traces → Click any trace with a red/low score  
📸 **What to capture:** The trace detail page showing:
- The conversation transcript on the left
- The evaluator scores on the right (with scores below 60 highlighted)
- The evaluator's reasoning text explaining *why* it scored low

---

### Screenshot 3 — Prompt Versions (Before & After)
📍 **Location:** Langfuse → Prompts → `demo_agent_full_demo_org_aaca0efd_d49a_4179_887e_89d2d7853096`  
📸 **What to capture:** 
- The version history showing production (old) and staging v17 (new)
- Click into each version to show the diff in the Discovery and Transitions sections

---

### Screenshot 4 — Dataset & Experiment Runs
📍 **Location:** Langfuse → Datasets → `Hobbes Sales Agent v1` → Runs tab  
📸 **What to capture:** The list of experiment runs showing:
- `ab-production-...` run with its scores
- `ab-staging-...` run with its scores
- The comparison between the two

---

### Screenshot 5 — Per-Evaluator Score Comparison
📍 **Location:** Langfuse → Datasets → `Hobbes Sales Agent v1` → Runs → click a run  
📸 **What to capture:** The detailed score breakdown per evaluator, showing the improvement from production to staging. Focus on:
- Discovery Execution Integrity: 46 → 61.5
- Problem Signal Understanding: 57 → 77.6
- Reasoning-to-Workflow Alignment: 57.3 → 74.6

---

### Screenshot 6 — Generated Transcript Example
📍 **Location:** Langfuse → Datasets → `Hobbes Sales Agent v1` → Runs → click `ab-staging-...` → click any item  
📸 **What to capture:** A full generated conversation transcript showing:
- The visitor asking questions according to their persona
- The agent responding with improved discovery and transition behavior
- Natural, multi-turn conversation flow

---

## 13. Summary & Recommendations

### What Happened
The Hobbes Prompt Optimization Pipeline automatically analyzed 100 real sales agent conversations, identified 5 recurring failure patterns, and applied 5 targeted changes to the agent's prompt. An A/B test confirmed the changes work: the new prompt scored **74.51** vs the old prompt's **64.95** — a **14.7% improvement**.

### What Changed
The core improvements focus on three themes:

1. **Better Discovery** — The agent no longer rushes to demo mode. It now takes time to understand the visitor's actual needs before presenting solutions.
2. **Smarter Transitions** — New rules prevent the agent from forcing demos on reluctant visitors or those with specific information prerequisites.
3. **Stronger Guardrails** — Clearer instructions prevent the agent from inventing pricing details or technical specifications.

### Recommended Next Steps

| Priority | Action | Why |
|----------|--------|-----|
| 1 | **Promote staging to production** | The A/B test passed — the staging prompt (v17) should replace the current production prompt |
| 2 | **Monitor Grounding & Guardrail scores** | The small regression (-4.4%) should be watched over the next 1-2 weeks |
| 3 | **Run the pipeline again in 2-4 weeks** | As more conversations accumulate, new patterns may emerge that warrant further optimization |
| 4 | **Add more test scenarios** | The current dataset has 4 items — adding more diverse scenarios (e.g., enterprise buyers, competitors, international visitors) would improve A/B test confidence |

### Pipeline Parameters Used

| Parameter | Value |
|-----------|-------|
| Max traces to analyze | 100 |
| Score threshold | 60% (scores below this are "low") |
| Min failed traces to proceed | 5 |
| Max prompt changes per run | 5 |
| Lookback period | 30 days |
| Qualification filter | OFF (analyze all conversations) |
| A/B test enabled | Yes |
| Target label | staging |

---

*Report generated automatically by the Hobbes Prompt Optimization Pipeline.*  
*Run ID: `45ec069a-b3e1-495d-a956-f4d8d9128057` | Duration: 22 minutes | Status: A/B Test Passed*
