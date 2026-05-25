-- Persisted local performance analytics for custom evaluator scoring.
-- Stores per-trace score facts plus precomputed hourly/day aggregates.

CREATE TABLE IF NOT EXISTS custom_eval_trace_scores (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    trace_id TEXT NOT NULL,
    score_name TEXT NOT NULL,
    criterion_key TEXT NOT NULL,
    criterion_name TEXT NOT NULL,
    set_id UUID NOT NULL REFERENCES custom_eval_sets(id) ON DELETE CASCADE,
    version_id UUID NOT NULL REFERENCES custom_eval_set_versions(id) ON DELETE CASCADE,
    score_value DOUBLE PRECISION NOT NULL,
    pass_threshold DOUBLE PRECISION,
    reasoning TEXT,
    trace_created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    source_run_id UUID REFERENCES custom_eval_scoring_runs(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS custom_eval_score_aggregates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    criterion_key TEXT NOT NULL,
    criterion_name TEXT NOT NULL,
    set_id UUID NOT NULL REFERENCES custom_eval_sets(id) ON DELETE CASCADE,
    version_id UUID NOT NULL REFERENCES custom_eval_set_versions(id) ON DELETE CASCADE,
    bucket_start TIMESTAMP WITH TIME ZONE NOT NULL,
    bucket_granularity TEXT NOT NULL,
    avg_score DOUBLE PRECISION NOT NULL,
    sample_count INTEGER NOT NULL DEFAULT 0,
    min_score DOUBLE PRECISION,
    max_score DOUBLE PRECISION,
    pass_rate DOUBLE PRECISION,
    last_scored_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_custom_eval_trace_scores_trace_criterion_version
    ON custom_eval_trace_scores (organization_id, trace_id, criterion_key, version_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_custom_eval_score_aggregates_bucket
    ON custom_eval_score_aggregates (
        organization_id,
        set_id,
        version_id,
        criterion_key,
        bucket_granularity,
        bucket_start
    );

CREATE INDEX IF NOT EXISTS idx_custom_eval_trace_scores_lookup
    ON custom_eval_trace_scores (organization_id, version_id, criterion_key, trace_created_at);
CREATE INDEX IF NOT EXISTS idx_custom_eval_score_aggregates_lookup
    ON custom_eval_score_aggregates (
        organization_id,
        version_id,
        criterion_key,
        bucket_granularity,
        bucket_start
    );

CREATE OR REPLACE FUNCTION update_custom_eval_trace_scores_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS custom_eval_trace_scores_updated_at ON custom_eval_trace_scores;
CREATE TRIGGER custom_eval_trace_scores_updated_at
    BEFORE UPDATE ON custom_eval_trace_scores
    FOR EACH ROW
    EXECUTE FUNCTION update_custom_eval_trace_scores_updated_at();

CREATE OR REPLACE FUNCTION update_custom_eval_score_aggregates_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS custom_eval_score_aggregates_updated_at ON custom_eval_score_aggregates;
CREATE TRIGGER custom_eval_score_aggregates_updated_at
    BEFORE UPDATE ON custom_eval_score_aggregates
    FOR EACH ROW
    EXECUTE FUNCTION update_custom_eval_score_aggregates_updated_at();

ALTER TABLE custom_eval_trace_scores ENABLE ROW LEVEL SECURITY;
ALTER TABLE custom_eval_score_aggregates ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_trace_scores' AND policyname = 'cets_sel_org'
    ) THEN
        CREATE POLICY "cets_sel_org"
            ON custom_eval_trace_scores
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_trace_scores' AND policyname = 'cets_ins_org'
    ) THEN
        CREATE POLICY "cets_ins_org"
            ON custom_eval_trace_scores
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_trace_scores' AND policyname = 'cets_upd_org'
    ) THEN
        CREATE POLICY "cets_upd_org"
            ON custom_eval_trace_scores
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_trace_scores' AND policyname = 'cets_del_org'
    ) THEN
        CREATE POLICY "cets_del_org"
            ON custom_eval_trace_scores
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_score_aggregates' AND policyname = 'cesa_sel_org'
    ) THEN
        CREATE POLICY "cesa_sel_org"
            ON custom_eval_score_aggregates
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_score_aggregates' AND policyname = 'cesa_ins_org'
    ) THEN
        CREATE POLICY "cesa_ins_org"
            ON custom_eval_score_aggregates
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_score_aggregates' AND policyname = 'cesa_upd_org'
    ) THEN
        CREATE POLICY "cesa_upd_org"
            ON custom_eval_score_aggregates
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_score_aggregates' AND policyname = 'cesa_del_org'
    ) THEN
        CREATE POLICY "cesa_del_org"
            ON custom_eval_score_aggregates
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

COMMENT ON TABLE custom_eval_trace_scores IS 'Persisted per-trace custom evaluator scores used to maintain performance analytics';
COMMENT ON TABLE custom_eval_score_aggregates IS 'Hourly/day aggregate score rollups for the custom evaluator performance page';
