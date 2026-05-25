-- Add eval/live source separation to custom performance analytics and create
-- persisted baseline live-trace performance tables.

ALTER TABLE custom_eval_trace_scores
    ADD COLUMN IF NOT EXISTS data_source TEXT NOT NULL DEFAULT 'live';

ALTER TABLE custom_eval_score_aggregates
    ADD COLUMN IF NOT EXISTS data_source TEXT NOT NULL DEFAULT 'live';

ALTER TABLE custom_eval_trace_scores
    DROP CONSTRAINT IF EXISTS uq_custom_eval_trace_scores_trace_criterion_version;
DROP INDEX IF EXISTS uq_custom_eval_trace_scores_trace_criterion_version;
ALTER TABLE custom_eval_trace_scores
    ADD CONSTRAINT uq_custom_eval_trace_scores_trace_criterion_version UNIQUE (
        organization_id,
        trace_id,
        criterion_key,
        version_id,
        data_source
    );

DROP INDEX IF EXISTS idx_custom_eval_trace_scores_lookup;
CREATE INDEX IF NOT EXISTS idx_custom_eval_trace_scores_lookup
    ON custom_eval_trace_scores (
        organization_id,
        data_source,
        version_id,
        criterion_key,
        trace_created_at
    );

ALTER TABLE custom_eval_score_aggregates
    DROP CONSTRAINT IF EXISTS uq_custom_eval_score_aggregates_bucket;
DROP INDEX IF EXISTS uq_custom_eval_score_aggregates_bucket;
ALTER TABLE custom_eval_score_aggregates
    ADD CONSTRAINT uq_custom_eval_score_aggregates_bucket UNIQUE (
        organization_id,
        set_id,
        version_id,
        criterion_key,
        data_source,
        bucket_granularity,
        bucket_start
    );

DROP INDEX IF EXISTS idx_custom_eval_score_aggregates_lookup;
CREATE INDEX IF NOT EXISTS idx_custom_eval_score_aggregates_lookup
    ON custom_eval_score_aggregates (
        organization_id,
        data_source,
        version_id,
        criterion_key,
        bucket_granularity,
        bucket_start
    );

CREATE TABLE IF NOT EXISTS baseline_trace_scores (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    trace_id TEXT NOT NULL,
    evaluator_name TEXT NOT NULL,
    data_source TEXT NOT NULL DEFAULT 'live',
    score_value DOUBLE PRECISION NOT NULL,
    reasoning TEXT,
    trace_created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    score_created_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS baseline_score_aggregates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    evaluator_name TEXT NOT NULL,
    data_source TEXT NOT NULL DEFAULT 'live',
    bucket_start TIMESTAMP WITH TIME ZONE NOT NULL,
    bucket_granularity TEXT NOT NULL,
    avg_score DOUBLE PRECISION NOT NULL,
    sample_count INTEGER NOT NULL DEFAULT 0,
    min_score DOUBLE PRECISION,
    max_score DOUBLE PRECISION,
    last_scored_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_baseline_trace_scores_trace_evaluator_source
    ON baseline_trace_scores (
        organization_id,
        trace_id,
        evaluator_name,
        data_source
    );

CREATE UNIQUE INDEX IF NOT EXISTS uq_baseline_score_aggregates_bucket
    ON baseline_score_aggregates (
        organization_id,
        evaluator_name,
        data_source,
        bucket_granularity,
        bucket_start
    );

CREATE INDEX IF NOT EXISTS idx_baseline_trace_scores_lookup
    ON baseline_trace_scores (
        organization_id,
        data_source,
        evaluator_name,
        trace_created_at
    );

CREATE INDEX IF NOT EXISTS idx_baseline_score_aggregates_lookup
    ON baseline_score_aggregates (
        organization_id,
        data_source,
        evaluator_name,
        bucket_granularity,
        bucket_start
    );

CREATE OR REPLACE FUNCTION update_baseline_trace_scores_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS baseline_trace_scores_updated_at ON baseline_trace_scores;
CREATE TRIGGER baseline_trace_scores_updated_at
    BEFORE UPDATE ON baseline_trace_scores
    FOR EACH ROW
    EXECUTE FUNCTION update_baseline_trace_scores_updated_at();

CREATE OR REPLACE FUNCTION update_baseline_score_aggregates_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS baseline_score_aggregates_updated_at ON baseline_score_aggregates;
CREATE TRIGGER baseline_score_aggregates_updated_at
    BEFORE UPDATE ON baseline_score_aggregates
    FOR EACH ROW
    EXECUTE FUNCTION update_baseline_score_aggregates_updated_at();

ALTER TABLE baseline_trace_scores ENABLE ROW LEVEL SECURITY;
ALTER TABLE baseline_score_aggregates ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'baseline_trace_scores' AND policyname = 'bts_sel_org'
    ) THEN
        CREATE POLICY "bts_sel_org"
            ON baseline_trace_scores
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'baseline_trace_scores' AND policyname = 'bts_ins_org'
    ) THEN
        CREATE POLICY "bts_ins_org"
            ON baseline_trace_scores
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'baseline_trace_scores' AND policyname = 'bts_upd_org'
    ) THEN
        CREATE POLICY "bts_upd_org"
            ON baseline_trace_scores
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'baseline_trace_scores' AND policyname = 'bts_del_org'
    ) THEN
        CREATE POLICY "bts_del_org"
            ON baseline_trace_scores
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'baseline_score_aggregates' AND policyname = 'bsa_sel_org'
    ) THEN
        CREATE POLICY "bsa_sel_org"
            ON baseline_score_aggregates
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'baseline_score_aggregates' AND policyname = 'bsa_ins_org'
    ) THEN
        CREATE POLICY "bsa_ins_org"
            ON baseline_score_aggregates
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'baseline_score_aggregates' AND policyname = 'bsa_upd_org'
    ) THEN
        CREATE POLICY "bsa_upd_org"
            ON baseline_score_aggregates
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'baseline_score_aggregates' AND policyname = 'bsa_del_org'
    ) THEN
        CREATE POLICY "bsa_del_org"
            ON baseline_score_aggregates
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

COMMENT ON TABLE baseline_trace_scores IS 'Persisted live/eval baseline evaluator scores fetched from Langfuse traces.';
COMMENT ON TABLE baseline_score_aggregates IS 'Hourly/day aggregate rollups for baseline evaluator performance.';
