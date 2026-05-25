-- Batch custom eval scoring: CDC schedule + run log tables.
-- One schedule row per org; one run row per pipeline execution.

-- ============================================================
-- 1. CDC / Schedule table
-- ============================================================

CREATE TABLE IF NOT EXISTS custom_eval_scoring_schedules (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL UNIQUE REFERENCES organizations(id) ON DELETE CASCADE,
    is_enabled      BOOLEAN NOT NULL DEFAULT TRUE,
    cron_expressions JSONB DEFAULT '[]'::jsonb,
    active_eval_set_versions JSONB DEFAULT '{}'::jsonb,
    first_run_at    TIMESTAMP WITH TIME ZONE,
    last_run_at     TIMESTAMP WITH TIME ZONE,
    last_run_status TEXT,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    updated_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at      TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at      TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- ============================================================
-- 2. Run log table
-- ============================================================

CREATE TABLE IF NOT EXISTS custom_eval_scoring_runs (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id   UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    schedule_id       UUID REFERENCES custom_eval_scoring_schedules(id) ON DELETE SET NULL,
    trigger_type      TEXT NOT NULL DEFAULT 'on_demand',
    status            TEXT NOT NULL DEFAULT 'pending',
    active_versions_used JSONB DEFAULT '{}'::jsonb,
    include_set_ids   JSONB,              -- deprecated: use select_criteria_keys (added in later migration)
    exclude_set_ids   JSONB,              -- deprecated: use select_criteria_keys (added in later migration)
    trace_window_start TIMESTAMP WITH TIME ZONE,
    trace_window_end  TIMESTAMP WITH TIME ZONE,
    traces_fetched    INTEGER DEFAULT 0,
    traces_already_scored INTEGER DEFAULT 0,
    traces_scored     INTEGER DEFAULT 0,
    traces_failed     INTEGER DEFAULT 0,
    scores_posted     INTEGER DEFAULT 0,
    error_message     TEXT,
    metadata          JSONB DEFAULT '{}'::jsonb,
    started_at        TIMESTAMP WITH TIME ZONE,
    completed_at      TIMESTAMP WITH TIME ZONE,
    created_at        TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at        TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- ============================================================
-- 3. Indexes
-- ============================================================

CREATE INDEX IF NOT EXISTS idx_scoring_runs_org_id
    ON custom_eval_scoring_runs(organization_id);
CREATE INDEX IF NOT EXISTS idx_scoring_runs_schedule_id
    ON custom_eval_scoring_runs(schedule_id);
CREATE INDEX IF NOT EXISTS idx_scoring_runs_status
    ON custom_eval_scoring_runs(status);
CREATE INDEX IF NOT EXISTS idx_scoring_runs_created_at
    ON custom_eval_scoring_runs(created_at DESC);

-- ============================================================
-- 4. updated_at triggers
-- ============================================================

CREATE OR REPLACE FUNCTION update_custom_eval_scoring_schedules_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS custom_eval_scoring_schedules_updated_at ON custom_eval_scoring_schedules;
CREATE TRIGGER custom_eval_scoring_schedules_updated_at
    BEFORE UPDATE ON custom_eval_scoring_schedules
    FOR EACH ROW
    EXECUTE FUNCTION update_custom_eval_scoring_schedules_updated_at();

CREATE OR REPLACE FUNCTION update_custom_eval_scoring_runs_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS custom_eval_scoring_runs_updated_at ON custom_eval_scoring_runs;
CREATE TRIGGER custom_eval_scoring_runs_updated_at
    BEFORE UPDATE ON custom_eval_scoring_runs
    FOR EACH ROW
    EXECUTE FUNCTION update_custom_eval_scoring_runs_updated_at();

-- ============================================================
-- 5. RLS policies
-- ============================================================

ALTER TABLE custom_eval_scoring_schedules ENABLE ROW LEVEL SECURITY;
ALTER TABLE custom_eval_scoring_runs ENABLE ROW LEVEL SECURITY;

-- RLS: custom_eval_scoring_schedules (direct org FK)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_scoring_schedules' AND policyname = 'cess_sel_org'
    ) THEN
        CREATE POLICY "cess_sel_org"
            ON custom_eval_scoring_schedules
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_scoring_schedules' AND policyname = 'cess_ins_org'
    ) THEN
        CREATE POLICY "cess_ins_org"
            ON custom_eval_scoring_schedules
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_scoring_schedules' AND policyname = 'cess_upd_org'
    ) THEN
        CREATE POLICY "cess_upd_org"
            ON custom_eval_scoring_schedules
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_scoring_schedules' AND policyname = 'cess_del_org'
    ) THEN
        CREATE POLICY "cess_del_org"
            ON custom_eval_scoring_schedules
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- RLS: custom_eval_scoring_runs (direct org FK)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_scoring_runs' AND policyname = 'cesr_sel_org'
    ) THEN
        CREATE POLICY "cesr_sel_org"
            ON custom_eval_scoring_runs
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_scoring_runs' AND policyname = 'cesr_ins_org'
    ) THEN
        CREATE POLICY "cesr_ins_org"
            ON custom_eval_scoring_runs
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_scoring_runs' AND policyname = 'cesr_upd_org'
    ) THEN
        CREATE POLICY "cesr_upd_org"
            ON custom_eval_scoring_runs
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_scoring_runs' AND policyname = 'cesr_del_org'
    ) THEN
        CREATE POLICY "cesr_del_org"
            ON custom_eval_scoring_runs
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ============================================================
-- 6. Comments
-- ============================================================

COMMENT ON TABLE custom_eval_scoring_schedules IS 'Per-org CDC / scheduling config for batch custom eval scoring';
COMMENT ON TABLE custom_eval_scoring_runs IS 'Run log for each batch custom eval scoring pipeline execution';

COMMENT ON COLUMN custom_eval_scoring_schedules.cron_expressions IS 'JSONB array of cron strings for future EventBridge scheduling';
COMMENT ON COLUMN custom_eval_scoring_schedules.active_eval_set_versions IS 'Snapshot of active version IDs at last run';
COMMENT ON COLUMN custom_eval_scoring_schedules.last_run_at IS 'Used as lower bound for next date-range trace fetch';
COMMENT ON COLUMN custom_eval_scoring_schedules.last_run_status IS 'running | completed | failed';

COMMENT ON COLUMN custom_eval_scoring_runs.trigger_type IS 'on_demand | cron | optimizer_preflight';
COMMENT ON COLUMN custom_eval_scoring_runs.status IS 'pending | running | completed | failed';
COMMENT ON COLUMN custom_eval_scoring_runs.active_versions_used IS 'Snapshot of {version_id: set_name} used for this run';
COMMENT ON COLUMN custom_eval_scoring_runs.metadata IS 'Flexible extras (failed_trace_ids, etc.)';
