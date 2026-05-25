-- Migration: Knowledge gap indexes and trace_id column widening
-- Date: 2026-03-19
-- Description:
--   - Add composite index (organization_id, status, created_at) on runs table
--   - Add composite index (organization_id, trace_id) on raw findings for dedup
--   - Widen trace_id from VARCHAR(128) to VARCHAR(256)

-- Composite index for efficient org+status+date queries on runs
CREATE INDEX IF NOT EXISTS idx_kg_runs_org_status_created
    ON knowledge_gap_analysis_runs(organization_id, status, created_at);

-- Composite index for deduplication lookups on raw findings
CREATE INDEX IF NOT EXISTS idx_kg_raw_findings_org_trace
    ON knowledge_gap_raw_findings(organization_id, trace_id);

-- Widen trace_id for future-proofing
ALTER TABLE knowledge_gap_raw_findings
    ALTER COLUMN trace_id TYPE VARCHAR(256);
