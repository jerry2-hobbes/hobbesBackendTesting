# Knowledge Gap Pipeline Guide

## Overview
The Knowledge Gap analysis pipeline is an offline, asynchronous background job that continuously analyzes recent interactions (Langfuse traces) to identify structural friction points. The _primary objective_ of this pipeline is to surface **"Unanswered Questions"** — specific instances where a user asked a question that the AI assistant failed to answer correctly, completely, or refused to answer.

By surfacing these gaps, teams can rapidly identify what knowledge is missing from the Knowledge Base or what instructions are causing the assistant to fail.

## Architecture

The pipeline uses a **3-Agent AI System** connected via a Change Data Capture (CDC) watermark.

### The 3-Agent Workflow
1. **Agent 1 (Flagging)**: Acts as a high-speed triage filter. Evaluates chunks of conversations to determine if the user asked an unanswered question, expressed frustration, or had to repeat themselves. Traces missing these signals are discarded.
2. **Agent 2 (Gap Analysis)**: Performs a deep analysis of flagged traces alongside the organization's existing knowledge context. It extracts structured `GapFinding` data, explicitly categorizing findings (e.g., `unanswered_question`, `missing_knowledge`, `segment_mismatch`).
3. **Agent 3 (Consolidation)**: Avoids duplicate alerts by merging newly discovered raw findings into existing `KnowledgeGapSummary` clusters. It intelligently increases occurrence counts and groups related questions.

### CDC Watermarking Mechanism
To ensure continuous operation without analyzing the same trace twice:
- The `KnowledgeGapAnalysisRun` tracks `trace_window_start`, `trace_window_end`, and `last_trace_created_at`.
- During the next run, the pipeline queries the most recent successful run and uses its `last_trace_created_at` as the start (`since`) time for fetching Langfuse traces.
- If no recent runs exist, it falls back to a default 7-day lookback window.

---

## Database Schema

```mermaid
erDiagram
    KnowledgeGapAnalysisRun ||--o{ KnowledgeGapRawFinding : "generates"
    KnowledgeGapAnalysisRun ||--o{ KnowledgeGapSummary : "updates/creates"
    Organization ||--o{ KnowledgeGapAnalysisRun : "owns"

    KnowledgeGapAnalysisRun {
        uuid id PK
        uuid organization_id FK
        datetime trace_window_start
        datetime trace_window_end
        datetime last_trace_created_at "CDC Mark"
        int traces_fetched
        int findings_created
        string status
    }

    KnowledgeGapRawFinding {
        uuid id PK
        uuid run_id FK
        string trace_id "Langfuse ID"
        jsonb finding_data "Pydantic output"
        boolean is_consolidated
    }

    KnowledgeGapSummary {
        uuid id PK
        uuid run_id FK
        string topic
        string category
        int occurrence_count
        jsonb raw_finding_ids
        string status "active | dismissed | resolved"
    }
```

---

## Monitoring

Use the API routes directly to trigger runs, inspect summaries, review raw
findings, and audit run history.

## Managing the Prompts
The logic for evaluating unanswered questions is located in `evals/knowledge_gap_service.py`. If the AI is over-flagging or under-flagging questions, you should adjust:
- `_call_flagging_llm(self, trace, model)` (Agent 1 target focus)
- `_run_gap_analysis_agent(self, trace, org_context)` (Agent 2 severity and framing definitions)
