-- Migration: Knowledge gap source_type — distinguish real-session vs simulated runs
-- Date: 2026-04-28
-- Description:
--   Adds source_type to knowledge_gap_analysis_runs (with optional source_batch_id
--   FK to eval_simulation_batches) and source_type to knowledge_gap_summaries so
--   gaps surfaced from simulations can be tagged, filtered, and consolidated
--   independently of real-traffic gaps. Cross-batch consolidation is intentional,
--   so summaries do not carry source_batch_id.
--
--   All additions are nullable / defaulted so the change is backward-compatible
--   with existing rows (which are all real-session by definition).

-- ═══════════════════════════════════════════════════════════════
-- knowledge_gap_analysis_runs
-- ═══════════════════════════════════════════════════════════════

ALTER TABLE knowledge_gap_analysis_runs
    ADD COLUMN IF NOT EXISTS source_type VARCHAR(32) NOT NULL DEFAULT 'real_session';

ALTER TABLE knowledge_gap_analysis_runs
    ADD COLUMN IF NOT EXISTS source_batch_id UUID NULL
        REFERENCES eval_simulation_batches(id) ON DELETE SET NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM   pg_constraint
        WHERE  conname = 'kg_runs_source_type_check'
    ) THEN
        ALTER TABLE knowledge_gap_analysis_runs
            ADD CONSTRAINT kg_runs_source_type_check
            CHECK (source_type IN ('real_session','simulated'));
    END IF;
END$$;

CREATE INDEX IF NOT EXISTS idx_kg_runs_org_source_started
    ON knowledge_gap_analysis_runs(organization_id, source_type, started_at DESC);

-- Helpful when joining findings -> runs to derive source attribution.
CREATE INDEX IF NOT EXISTS idx_kg_runs_source_batch
    ON knowledge_gap_analysis_runs(source_batch_id)
    WHERE source_batch_id IS NOT NULL;

-- ═══════════════════════════════════════════════════════════════
-- knowledge_gap_summaries
-- ═══════════════════════════════════════════════════════════════
--
-- NOTE: source_batch_id is intentionally NOT added here. Simulated summaries
-- aggregate across batches (cross-batch consolidation), so a single batch ID
-- would be misleading. Per-batch attribution is preserved at the finding level
-- via raw_finding_ids -> KnowledgeGapRawFinding.run_id -> run.source_batch_id.

ALTER TABLE knowledge_gap_summaries
    ADD COLUMN IF NOT EXISTS source_type VARCHAR(32) NOT NULL DEFAULT 'real_session';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM   pg_constraint
        WHERE  conname = 'kg_summaries_source_type_check'
    ) THEN
        ALTER TABLE knowledge_gap_summaries
            ADD CONSTRAINT kg_summaries_source_type_check
            CHECK (source_type IN ('real_session','simulated'));
    END IF;
END$$;

-- Composite index for the list endpoint, which filters by status + source_type
-- and orders by last_seen_at. Keeps the existing (organization_id, status)
-- index intact.
CREATE INDEX IF NOT EXISTS idx_kg_summaries_org_source_status_seen
    ON knowledge_gap_summaries(organization_id, source_type, status, last_seen_at DESC);
