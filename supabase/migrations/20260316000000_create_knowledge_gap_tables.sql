-- Migration: Create knowledge gap analysis tables
-- Date: 2026-03-16
-- Description: Tables for the three-agent knowledge gap analysis pipeline
--   - Schedules (CDC watermark per org)
--   - Runs (pipeline execution logs)
--   - Raw Findings (append-only Agent 2 output)
--   - Summaries (user-facing consolidated gaps)

-- ═══════════════════════════════════════════════════════════════
-- 1. knowledge_gap_analysis_schedules
-- ═══════════════════════════════════════════════════════════════

CREATE TABLE IF NOT EXISTS knowledge_gap_analysis_schedules (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    last_run_at TIMESTAMP WITH TIME ZONE,
    last_run_status VARCHAR(32),
    first_run_at TIMESTAMP WITH TIME ZONE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),

    CONSTRAINT uq_kg_schedules_org UNIQUE (organization_id)
);

CREATE INDEX IF NOT EXISTS idx_kg_schedules_org ON knowledge_gap_analysis_schedules(organization_id);

-- ═══════════════════════════════════════════════════════════════
-- 2. knowledge_gap_analysis_runs
-- ═══════════════════════════════════════════════════════════════

CREATE TABLE IF NOT EXISTS knowledge_gap_analysis_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    schedule_id UUID REFERENCES knowledge_gap_analysis_schedules(id) ON DELETE SET NULL,
    trigger_type VARCHAR(32) NOT NULL DEFAULT 'on_demand',
    status VARCHAR(32) NOT NULL DEFAULT 'pending',
    trace_window_start TIMESTAMP WITH TIME ZONE,
    trace_window_end TIMESTAMP WITH TIME ZONE,
    traces_fetched INTEGER NOT NULL DEFAULT 0,
    traces_flagged INTEGER NOT NULL DEFAULT 0,
    traces_analyzed INTEGER NOT NULL DEFAULT 0,
    findings_created INTEGER NOT NULL DEFAULT 0,
    consolidation_status VARCHAR(32),
    summaries_created INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    metadata JSONB,
    processed_trace_ids JSONB,
    started_at TIMESTAMP WITH TIME ZONE,
    completed_at TIMESTAMP WITH TIME ZONE,
    last_trace_created_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_kg_runs_org ON knowledge_gap_analysis_runs(organization_id);
CREATE INDEX IF NOT EXISTS idx_kg_runs_schedule ON knowledge_gap_analysis_runs(schedule_id);
CREATE INDEX IF NOT EXISTS idx_kg_runs_status ON knowledge_gap_analysis_runs(status);

-- ═══════════════════════════════════════════════════════════════
-- 3. knowledge_gap_raw_findings
-- ═══════════════════════════════════════════════════════════════

CREATE TABLE IF NOT EXISTS knowledge_gap_raw_findings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    run_id UUID NOT NULL REFERENCES knowledge_gap_analysis_runs(id) ON DELETE CASCADE,
    trace_id VARCHAR(128) NOT NULL,
    trace_created_at TIMESTAMP WITH TIME ZONE,
    finding_data JSONB NOT NULL,
    is_consolidated BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_kg_raw_findings_org ON knowledge_gap_raw_findings(organization_id);
CREATE INDEX IF NOT EXISTS idx_kg_raw_findings_run ON knowledge_gap_raw_findings(run_id);
CREATE INDEX IF NOT EXISTS idx_kg_raw_findings_org_consolidated
    ON knowledge_gap_raw_findings(organization_id, is_consolidated);

-- ═══════════════════════════════════════════════════════════════
-- 4. knowledge_gap_summaries
-- ═══════════════════════════════════════════════════════════════

CREATE TABLE IF NOT EXISTS knowledge_gap_summaries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    run_id UUID REFERENCES knowledge_gap_analysis_runs(id) ON DELETE SET NULL,
    topic VARCHAR(255) NOT NULL,
    category VARCHAR(32) NOT NULL,
    summary TEXT NOT NULL,
    occurrence_count INTEGER NOT NULL DEFAULT 1,
    raw_finding_ids JSONB,
    suggested_action TEXT,
    status VARCHAR(32) NOT NULL DEFAULT 'active',
    first_seen_at TIMESTAMP WITH TIME ZONE,
    last_seen_at TIMESTAMP WITH TIME ZONE,
    dismissed_at TIMESTAMP WITH TIME ZONE,
    resolved_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_kg_summaries_org ON knowledge_gap_summaries(organization_id);
CREATE INDEX IF NOT EXISTS idx_kg_summaries_run ON knowledge_gap_summaries(run_id);
CREATE INDEX IF NOT EXISTS idx_kg_summaries_org_status
    ON knowledge_gap_summaries(organization_id, status);

-- ═══════════════════════════════════════════════════════════════
-- updated_at triggers
-- ═══════════════════════════════════════════════════════════════

CREATE OR REPLACE FUNCTION update_knowledge_gap_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS kg_schedules_updated_at ON knowledge_gap_analysis_schedules;
CREATE TRIGGER kg_schedules_updated_at
    BEFORE UPDATE ON knowledge_gap_analysis_schedules
    FOR EACH ROW
    EXECUTE FUNCTION update_knowledge_gap_updated_at();

DROP TRIGGER IF EXISTS kg_runs_updated_at ON knowledge_gap_analysis_runs;
CREATE TRIGGER kg_runs_updated_at
    BEFORE UPDATE ON knowledge_gap_analysis_runs
    FOR EACH ROW
    EXECUTE FUNCTION update_knowledge_gap_updated_at();

DROP TRIGGER IF EXISTS kg_raw_findings_updated_at ON knowledge_gap_raw_findings;
CREATE TRIGGER kg_raw_findings_updated_at
    BEFORE UPDATE ON knowledge_gap_raw_findings
    FOR EACH ROW
    EXECUTE FUNCTION update_knowledge_gap_updated_at();

DROP TRIGGER IF EXISTS kg_summaries_updated_at ON knowledge_gap_summaries;
CREATE TRIGGER kg_summaries_updated_at
    BEFORE UPDATE ON knowledge_gap_summaries
    FOR EACH ROW
    EXECUTE FUNCTION update_knowledge_gap_updated_at();

-- ═══════════════════════════════════════════════════════════════
-- Comments
-- ═══════════════════════════════════════════════════════════════

COMMENT ON TABLE knowledge_gap_analysis_schedules IS 'CDC watermark and enablement per organization for knowledge gap analysis';
COMMENT ON TABLE knowledge_gap_analysis_runs IS 'Execution log for each knowledge gap pipeline run';
COMMENT ON TABLE knowledge_gap_raw_findings IS 'Append-only raw findings from Agent 2 gap analysis';
COMMENT ON TABLE knowledge_gap_summaries IS 'User-facing consolidated knowledge gap summaries';

COMMENT ON COLUMN knowledge_gap_raw_findings.is_consolidated IS 'FALSE until Agent 3 processes this finding into a summary';
COMMENT ON COLUMN knowledge_gap_raw_findings.finding_data IS 'Full GapFinding Pydantic output as JSONB';
COMMENT ON COLUMN knowledge_gap_analysis_runs.metadata IS 'Runtime metadata (current_phase, standalone_consolidation flag, etc)';
COMMENT ON COLUMN knowledge_gap_summaries.status IS 'active | dismissed | resolved';
