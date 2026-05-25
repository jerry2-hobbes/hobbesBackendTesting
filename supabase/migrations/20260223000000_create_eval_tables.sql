-- Create evaluation datasets and runs tables

CREATE TABLE IF NOT EXISTS eval_datasets (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    prompt_name TEXT NOT NULL,
    input_schema JSONB,
    output_schema JSONB,
    langfuse_dataset_id TEXT,
    metadata JSONB,
    is_active BOOLEAN DEFAULT TRUE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    updated_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS eval_dataset_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    dataset_id UUID NOT NULL REFERENCES eval_datasets(id) ON DELETE CASCADE,
    input_vars JSONB NOT NULL,
    expected_output TEXT,
    langfuse_item_id TEXT,
    metadata JSONB,
    order_index INTEGER,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    updated_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS eval_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    dataset_id UUID NOT NULL REFERENCES eval_datasets(id) ON DELETE CASCADE,
    prompt_name TEXT NOT NULL,
    prompt_version TEXT,
    langfuse_run_id TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    config JSONB,
    metrics JSONB,
    metadata JSONB,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    started_at TIMESTAMP WITH TIME ZONE,
    completed_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS eval_run_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES eval_runs(id) ON DELETE CASCADE,
    dataset_item_id UUID NOT NULL REFERENCES eval_dataset_items(id) ON DELETE CASCADE,
    input_vars JSONB NOT NULL,
    output TEXT,
    scores JSONB,
    status TEXT NOT NULL DEFAULT 'queued',
    trace_id TEXT,
    langfuse_trace_id TEXT,
    error_message TEXT,
    started_at TIMESTAMP WITH TIME ZONE,
    completed_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_eval_datasets_org_id ON eval_datasets(organization_id);
CREATE INDEX IF NOT EXISTS idx_eval_dataset_items_dataset_id ON eval_dataset_items(dataset_id);
CREATE INDEX IF NOT EXISTS idx_eval_dataset_items_order_index ON eval_dataset_items(order_index);
CREATE INDEX IF NOT EXISTS idx_eval_runs_org_id ON eval_runs(organization_id);
CREATE INDEX IF NOT EXISTS idx_eval_runs_dataset_id ON eval_runs(dataset_id);
CREATE INDEX IF NOT EXISTS idx_eval_runs_status ON eval_runs(status);
CREATE INDEX IF NOT EXISTS idx_eval_run_items_run_id ON eval_run_items(run_id);
CREATE INDEX IF NOT EXISTS idx_eval_run_items_status ON eval_run_items(status);

-- updated_at triggers
CREATE OR REPLACE FUNCTION update_eval_datasets_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS eval_datasets_updated_at ON eval_datasets;
CREATE TRIGGER eval_datasets_updated_at
    BEFORE UPDATE ON eval_datasets
    FOR EACH ROW
    EXECUTE FUNCTION update_eval_datasets_updated_at();

CREATE OR REPLACE FUNCTION update_eval_dataset_items_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS eval_dataset_items_updated_at ON eval_dataset_items;
CREATE TRIGGER eval_dataset_items_updated_at
    BEFORE UPDATE ON eval_dataset_items
    FOR EACH ROW
    EXECUTE FUNCTION update_eval_dataset_items_updated_at();

CREATE OR REPLACE FUNCTION update_eval_runs_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS eval_runs_updated_at ON eval_runs;
CREATE TRIGGER eval_runs_updated_at
    BEFORE UPDATE ON eval_runs
    FOR EACH ROW
    EXECUTE FUNCTION update_eval_runs_updated_at();

CREATE OR REPLACE FUNCTION update_eval_run_items_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS eval_run_items_updated_at ON eval_run_items;
CREATE TRIGGER eval_run_items_updated_at
    BEFORE UPDATE ON eval_run_items
    FOR EACH ROW
    EXECUTE FUNCTION update_eval_run_items_updated_at();

-- Enable RLS
ALTER TABLE eval_datasets ENABLE ROW LEVEL SECURITY;
ALTER TABLE eval_dataset_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE eval_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE eval_run_items ENABLE ROW LEVEL SECURITY;

-- RLS: eval_datasets
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_datasets'
          AND policyname = 'Users can view eval datasets from their organization'
    ) THEN
        CREATE POLICY "Users can view eval datasets from their organization"
            ON eval_datasets
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_datasets'
          AND policyname = 'Users can create eval datasets for their organization'
    ) THEN
        CREATE POLICY "Users can create eval datasets for their organization"
            ON eval_datasets
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_datasets'
          AND policyname = 'Users can update eval datasets from their organization'
    ) THEN
        CREATE POLICY "Users can update eval datasets from their organization"
            ON eval_datasets
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_datasets'
          AND policyname = 'Users can delete eval datasets from their organization'
    ) THEN
        CREATE POLICY "Users can delete eval datasets from their organization"
            ON eval_datasets
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- RLS: eval_dataset_items (via dataset org)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_dataset_items'
          AND policyname = 'Users can view eval dataset items from their organization'
    ) THEN
        CREATE POLICY "Users can view eval dataset items from their organization"
            ON eval_dataset_items
            FOR SELECT
            USING (
                EXISTS (
                    SELECT 1 FROM eval_datasets d
                    WHERE d.id = eval_dataset_items.dataset_id
                      AND d.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_dataset_items'
          AND policyname = 'Users can create eval dataset items for their organization'
    ) THEN
        CREATE POLICY "Users can create eval dataset items for their organization"
            ON eval_dataset_items
            FOR INSERT
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM eval_datasets d
                    WHERE d.id = eval_dataset_items.dataset_id
                      AND d.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_dataset_items'
          AND policyname = 'Users can update eval dataset items from their organization'
    ) THEN
        CREATE POLICY "Users can update eval dataset items from their organization"
            ON eval_dataset_items
            FOR UPDATE
            USING (
                EXISTS (
                    SELECT 1 FROM eval_datasets d
                    WHERE d.id = eval_dataset_items.dataset_id
                      AND d.organization_id = public.get_user_organization_id()
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM eval_datasets d
                    WHERE d.id = eval_dataset_items.dataset_id
                      AND d.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_dataset_items'
          AND policyname = 'Users can delete eval dataset items from their organization'
    ) THEN
        CREATE POLICY "Users can delete eval dataset items from their organization"
            ON eval_dataset_items
            FOR DELETE
            USING (
                EXISTS (
                    SELECT 1 FROM eval_datasets d
                    WHERE d.id = eval_dataset_items.dataset_id
                      AND d.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- RLS: eval_runs
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_runs'
          AND policyname = 'Users can view eval runs from their organization'
    ) THEN
        CREATE POLICY "Users can view eval runs from their organization"
            ON eval_runs
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_runs'
          AND policyname = 'Users can create eval runs for their organization'
    ) THEN
        CREATE POLICY "Users can create eval runs for their organization"
            ON eval_runs
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_runs'
          AND policyname = 'Users can update eval runs from their organization'
    ) THEN
        CREATE POLICY "Users can update eval runs from their organization"
            ON eval_runs
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_runs'
          AND policyname = 'Users can delete eval runs from their organization'
    ) THEN
        CREATE POLICY "Users can delete eval runs from their organization"
            ON eval_runs
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- RLS: eval_run_items (via run org)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_run_items'
          AND policyname = 'Users can view eval run items from their organization'
    ) THEN
        CREATE POLICY "Users can view eval run items from their organization"
            ON eval_run_items
            FOR SELECT
            USING (
                EXISTS (
                    SELECT 1 FROM eval_runs r
                    WHERE r.id = eval_run_items.run_id
                      AND r.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_run_items'
          AND policyname = 'Users can create eval run items for their organization'
    ) THEN
        CREATE POLICY "Users can create eval run items for their organization"
            ON eval_run_items
            FOR INSERT
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM eval_runs r
                    WHERE r.id = eval_run_items.run_id
                      AND r.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_run_items'
          AND policyname = 'Users can update eval run items from their organization'
    ) THEN
        CREATE POLICY "Users can update eval run items from their organization"
            ON eval_run_items
            FOR UPDATE
            USING (
                EXISTS (
                    SELECT 1 FROM eval_runs r
                    WHERE r.id = eval_run_items.run_id
                      AND r.organization_id = public.get_user_organization_id()
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM eval_runs r
                    WHERE r.id = eval_run_items.run_id
                      AND r.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_run_items'
          AND policyname = 'Users can delete eval run items from their organization'
    ) THEN
        CREATE POLICY "Users can delete eval run items from their organization"
            ON eval_run_items
            FOR DELETE
            USING (
                EXISTS (
                    SELECT 1 FROM eval_runs r
                    WHERE r.id = eval_run_items.run_id
                      AND r.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;
