-- Migration: Create customer demo recipe draft tables
-- Created: 2026-05-14 19:34:08 PDT
-- Description: Stores organization-scoped customer demo recipe drafts and
--              immutable recipe JSON snapshots for managed repo demos.

BEGIN;

-- ============================================================================
-- TABLE: customer_demo_recipe_records
-- ============================================================================
CREATE TABLE IF NOT EXISTS customer_demo_recipe_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    updated_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,

    recipe_key TEXT NOT NULL,
    customer_key TEXT NOT NULL,
    display_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    latest_version_number INTEGER NOT NULL DEFAULT 0,
    metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT uq_customer_demo_recipe_records_org_key
        UNIQUE (organization_id, recipe_key),
    CONSTRAINT ck_customer_demo_recipe_records_status
        CHECK (status IN ('draft', 'pending_review', 'approved', 'verified', 'active', 'archived'))
);

CREATE INDEX IF NOT EXISTS idx_customer_demo_recipe_records_org_updated
    ON customer_demo_recipe_records(organization_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_customer_demo_recipe_records_org_status
    ON customer_demo_recipe_records(organization_id, status);
CREATE INDEX IF NOT EXISTS idx_customer_demo_recipe_records_customer_key
    ON customer_demo_recipe_records(customer_key);

-- ============================================================================
-- TABLE: customer_demo_recipe_versions
-- ============================================================================
CREATE TABLE IF NOT EXISTS customer_demo_recipe_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    recipe_record_id UUID NOT NULL REFERENCES customer_demo_recipe_records(id) ON DELETE CASCADE,
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,

    version_number INTEGER NOT NULL,
    recipe_json JSONB NOT NULL,
    metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    source TEXT,
    change_summary TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT uq_customer_demo_recipe_versions_record_version
        UNIQUE (recipe_record_id, version_number)
);

CREATE INDEX IF NOT EXISTS idx_customer_demo_recipe_versions_org_created
    ON customer_demo_recipe_versions(organization_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_customer_demo_recipe_versions_record_created
    ON customer_demo_recipe_versions(recipe_record_id, created_at DESC);

-- ============================================================================
-- TRIGGER: Auto-update updated_at timestamp
-- ============================================================================
CREATE OR REPLACE FUNCTION update_customer_demo_recipe_records_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trigger_customer_demo_recipe_records_updated_at
    ON customer_demo_recipe_records;

CREATE TRIGGER trigger_customer_demo_recipe_records_updated_at
    BEFORE UPDATE ON customer_demo_recipe_records
    FOR EACH ROW
    EXECUTE FUNCTION update_customer_demo_recipe_records_updated_at();

-- ============================================================================
-- RLS: customer_demo_recipe_records
-- ============================================================================
ALTER TABLE customer_demo_recipe_records ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'customer_demo_recipe_records'
          AND policyname = 'Users can view customer demo recipe records from their organization'
    ) THEN
        CREATE POLICY "Users can view customer demo recipe records from their organization"
            ON customer_demo_recipe_records
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'customer_demo_recipe_records'
          AND policyname = 'Users can create customer demo recipe records for their organization'
    ) THEN
        CREATE POLICY "Users can create customer demo recipe records for their organization"
            ON customer_demo_recipe_records
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'customer_demo_recipe_records'
          AND policyname = 'Users can update customer demo recipe records from their organization'
    ) THEN
        CREATE POLICY "Users can update customer demo recipe records from their organization"
            ON customer_demo_recipe_records
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ============================================================================
-- RLS: customer_demo_recipe_versions
-- ============================================================================
ALTER TABLE customer_demo_recipe_versions ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'customer_demo_recipe_versions'
          AND policyname = 'Users can view customer demo recipe versions from their organization'
    ) THEN
        CREATE POLICY "Users can view customer demo recipe versions from their organization"
            ON customer_demo_recipe_versions
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'customer_demo_recipe_versions'
          AND policyname = 'Users can create customer demo recipe versions for their organization'
    ) THEN
        CREATE POLICY "Users can create customer demo recipe versions for their organization"
            ON customer_demo_recipe_versions
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ============================================================================
-- COMMENTS
-- ============================================================================
COMMENT ON TABLE customer_demo_recipe_records IS 'Organization-scoped mutable metadata for customer demo recipe drafts.';
COMMENT ON COLUMN customer_demo_recipe_records.recipe_key IS 'Stable customer/demo recipe key, unique within an organization.';
COMMENT ON COLUMN customer_demo_recipe_records.customer_key IS 'External/customer-facing identifier used to group managed recipe work.';
COMMENT ON COLUMN customer_demo_recipe_records.latest_version_number IS 'Latest immutable snapshot version stored in customer_demo_recipe_versions.';
COMMENT ON COLUMN customer_demo_recipe_records.metadata_json IS 'Non-sensitive draft metadata such as repo selection and indexing status.';

COMMENT ON TABLE customer_demo_recipe_versions IS 'Immutable JSON snapshots for customer demo recipe draft versions.';
COMMENT ON COLUMN customer_demo_recipe_versions.recipe_json IS 'Versioned customer demo recipe JSON payload used to prepare and launch managed demos.';
COMMENT ON COLUMN customer_demo_recipe_versions.metadata_json IS 'Non-sensitive metadata captured with this recipe version.';
COMMENT ON COLUMN customer_demo_recipe_versions.source IS 'Origin of the version, such as github_draft, manual_edit, or verification.';
COMMENT ON COLUMN customer_demo_recipe_versions.change_summary IS 'Human-readable summary of what changed in this version.';

COMMIT;
