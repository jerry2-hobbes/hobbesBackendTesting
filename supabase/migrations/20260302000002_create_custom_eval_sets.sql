-- Org-scoped custom evaluator sets with immutable versions.
-- Supports customer-defined evaluation criteria and version control.

CREATE TABLE IF NOT EXISTS custom_eval_sets (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    active_version_id UUID,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    updated_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS custom_eval_set_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    set_id UUID NOT NULL REFERENCES custom_eval_sets(id) ON DELETE CASCADE,
    version_number INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    model_name TEXT NOT NULL DEFAULT 'gemini-2.5-flash',
    temperature DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    notes TEXT,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    published_at TIMESTAMP WITH TIME ZONE,
    archived_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS custom_eval_criteria (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    set_version_id UUID NOT NULL REFERENCES custom_eval_set_versions(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    name TEXT NOT NULL,
    rubric TEXT NOT NULL,
    score_type TEXT NOT NULL DEFAULT 'continuous_0_1',
    pass_threshold DOUBLE PRECISION,
    weight DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    order_index INTEGER NOT NULL DEFAULT 0,
    is_required BOOLEAN NOT NULL DEFAULT TRUE,
    metadata JSONB,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    updated_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Add active-version FK after both tables exist.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'fk_custom_eval_sets_active_version'
          AND conrelid = 'custom_eval_sets'::regclass
    ) THEN
        ALTER TABLE custom_eval_sets
            ADD CONSTRAINT fk_custom_eval_sets_active_version
            FOREIGN KEY (active_version_id)
            REFERENCES custom_eval_set_versions(id)
            ON DELETE SET NULL;
    END IF;
END$$;

-- Link eval runs to the custom evaluator version used for scoring.
ALTER TABLE eval_runs
ADD COLUMN IF NOT EXISTS custom_eval_set_version_id UUID REFERENCES custom_eval_set_versions(id) ON DELETE SET NULL;

-- Indexes & uniqueness guards
CREATE UNIQUE INDEX IF NOT EXISTS uq_custom_eval_sets_org_name
    ON custom_eval_sets (organization_id, name);
CREATE UNIQUE INDEX IF NOT EXISTS uq_custom_eval_set_versions_set_version
    ON custom_eval_set_versions (set_id, version_number);
CREATE UNIQUE INDEX IF NOT EXISTS uq_custom_eval_criteria_version_key
    ON custom_eval_criteria (set_version_id, key);

CREATE INDEX IF NOT EXISTS idx_custom_eval_sets_org_id ON custom_eval_sets(organization_id);
CREATE INDEX IF NOT EXISTS idx_custom_eval_set_versions_set_id ON custom_eval_set_versions(set_id);
CREATE INDEX IF NOT EXISTS idx_custom_eval_set_versions_status ON custom_eval_set_versions(status);
CREATE INDEX IF NOT EXISTS idx_custom_eval_criteria_set_version_id ON custom_eval_criteria(set_version_id);
CREATE INDEX IF NOT EXISTS idx_custom_eval_criteria_set_version_order ON custom_eval_criteria(set_version_id, order_index);
CREATE INDEX IF NOT EXISTS idx_eval_runs_custom_eval_set_version_id ON eval_runs(custom_eval_set_version_id);

-- updated_at triggers
CREATE OR REPLACE FUNCTION update_custom_eval_sets_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS custom_eval_sets_updated_at ON custom_eval_sets;
CREATE TRIGGER custom_eval_sets_updated_at
    BEFORE UPDATE ON custom_eval_sets
    FOR EACH ROW
    EXECUTE FUNCTION update_custom_eval_sets_updated_at();

CREATE OR REPLACE FUNCTION update_custom_eval_set_versions_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS custom_eval_set_versions_updated_at ON custom_eval_set_versions;
CREATE TRIGGER custom_eval_set_versions_updated_at
    BEFORE UPDATE ON custom_eval_set_versions
    FOR EACH ROW
    EXECUTE FUNCTION update_custom_eval_set_versions_updated_at();

CREATE OR REPLACE FUNCTION update_custom_eval_criteria_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS custom_eval_criteria_updated_at ON custom_eval_criteria;
CREATE TRIGGER custom_eval_criteria_updated_at
    BEFORE UPDATE ON custom_eval_criteria
    FOR EACH ROW
    EXECUTE FUNCTION update_custom_eval_criteria_updated_at();

-- Enable RLS
ALTER TABLE custom_eval_sets ENABLE ROW LEVEL SECURITY;
ALTER TABLE custom_eval_set_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE custom_eval_criteria ENABLE ROW LEVEL SECURITY;

-- RLS: custom_eval_sets
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_sets' AND policyname = 'ces_sel_org'
    ) THEN
        CREATE POLICY "ces_sel_org"
            ON custom_eval_sets
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_sets' AND policyname = 'ces_ins_org'
    ) THEN
        CREATE POLICY "ces_ins_org"
            ON custom_eval_sets
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_sets' AND policyname = 'ces_upd_org'
    ) THEN
        CREATE POLICY "ces_upd_org"
            ON custom_eval_sets
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_sets' AND policyname = 'ces_del_org'
    ) THEN
        CREATE POLICY "ces_del_org"
            ON custom_eval_sets
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- RLS: custom_eval_set_versions (via set org)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_set_versions' AND policyname = 'csv_sel_org'
    ) THEN
        CREATE POLICY "csv_sel_org"
            ON custom_eval_set_versions
            FOR SELECT
            USING (
                EXISTS (
                    SELECT 1 FROM custom_eval_sets s
                    WHERE s.id = custom_eval_set_versions.set_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_set_versions' AND policyname = 'csv_ins_org'
    ) THEN
        CREATE POLICY "csv_ins_org"
            ON custom_eval_set_versions
            FOR INSERT
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM custom_eval_sets s
                    WHERE s.id = custom_eval_set_versions.set_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_set_versions' AND policyname = 'csv_upd_org'
    ) THEN
        CREATE POLICY "csv_upd_org"
            ON custom_eval_set_versions
            FOR UPDATE
            USING (
                EXISTS (
                    SELECT 1 FROM custom_eval_sets s
                    WHERE s.id = custom_eval_set_versions.set_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM custom_eval_sets s
                    WHERE s.id = custom_eval_set_versions.set_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_set_versions' AND policyname = 'csv_del_org'
    ) THEN
        CREATE POLICY "csv_del_org"
            ON custom_eval_set_versions
            FOR DELETE
            USING (
                EXISTS (
                    SELECT 1 FROM custom_eval_sets s
                    WHERE s.id = custom_eval_set_versions.set_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- RLS: custom_eval_criteria (via set version -> set org)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_criteria' AND policyname = 'cec_sel_org'
    ) THEN
        CREATE POLICY "cec_sel_org"
            ON custom_eval_criteria
            FOR SELECT
            USING (
                EXISTS (
                    SELECT 1
                    FROM custom_eval_set_versions v
                    JOIN custom_eval_sets s ON s.id = v.set_id
                    WHERE v.id = custom_eval_criteria.set_version_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_criteria' AND policyname = 'cec_ins_org'
    ) THEN
        CREATE POLICY "cec_ins_org"
            ON custom_eval_criteria
            FOR INSERT
            WITH CHECK (
                EXISTS (
                    SELECT 1
                    FROM custom_eval_set_versions v
                    JOIN custom_eval_sets s ON s.id = v.set_id
                    WHERE v.id = custom_eval_criteria.set_version_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_criteria' AND policyname = 'cec_upd_org'
    ) THEN
        CREATE POLICY "cec_upd_org"
            ON custom_eval_criteria
            FOR UPDATE
            USING (
                EXISTS (
                    SELECT 1
                    FROM custom_eval_set_versions v
                    JOIN custom_eval_sets s ON s.id = v.set_id
                    WHERE v.id = custom_eval_criteria.set_version_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1
                    FROM custom_eval_set_versions v
                    JOIN custom_eval_sets s ON s.id = v.set_id
                    WHERE v.id = custom_eval_criteria.set_version_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'custom_eval_criteria' AND policyname = 'cec_del_org'
    ) THEN
        CREATE POLICY "cec_del_org"
            ON custom_eval_criteria
            FOR DELETE
            USING (
                EXISTS (
                    SELECT 1
                    FROM custom_eval_set_versions v
                    JOIN custom_eval_sets s ON s.id = v.set_id
                    WHERE v.id = custom_eval_criteria.set_version_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

COMMENT ON TABLE custom_eval_sets IS 'Organization-level evaluator sets with active published versions';
COMMENT ON TABLE custom_eval_set_versions IS 'Immutable evaluator set versions used by eval runs';
COMMENT ON TABLE custom_eval_criteria IS 'Per-version scoring criteria and rubrics for custom evaluators';
COMMENT ON COLUMN eval_runs.custom_eval_set_version_id IS 'Optional custom evaluator version used for this run';
