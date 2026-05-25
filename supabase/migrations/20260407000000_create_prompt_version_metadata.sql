-- Canonical metadata for org-scoped prompt versions shown in version history UI.

CREATE TABLE IF NOT EXISTS prompt_version_metadata (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    prompt_name TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_by TEXT,
    summary TEXT,
    full_summary TEXT,
    source_type TEXT,
    optimization_run_id UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'uq_prompt_version_metadata_org_prompt_version'
    ) THEN
        ALTER TABLE prompt_version_metadata
            ADD CONSTRAINT uq_prompt_version_metadata_org_prompt_version
            UNIQUE (organization_id, prompt_name, version);
    END IF;
END$$;

CREATE INDEX IF NOT EXISTS idx_prompt_version_metadata_org_prompt
    ON prompt_version_metadata(organization_id, prompt_name);

CREATE INDEX IF NOT EXISTS idx_prompt_version_metadata_optimization_run
    ON prompt_version_metadata(optimization_run_id);

CREATE OR REPLACE FUNCTION update_prompt_version_metadata_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS prompt_version_metadata_updated_at ON prompt_version_metadata;
CREATE TRIGGER prompt_version_metadata_updated_at
    BEFORE UPDATE ON prompt_version_metadata
    FOR EACH ROW
    EXECUTE FUNCTION update_prompt_version_metadata_updated_at();

ALTER TABLE prompt_version_metadata ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'prompt_version_metadata'
          AND policyname = 'Users can view prompt version metadata from their organization'
    ) THEN
        CREATE POLICY "Users can view prompt version metadata from their organization"
            ON prompt_version_metadata
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'prompt_version_metadata'
          AND policyname = 'Users can create prompt version metadata for their organization'
    ) THEN
        CREATE POLICY "Users can create prompt version metadata for their organization"
            ON prompt_version_metadata
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'prompt_version_metadata'
          AND policyname = 'Users can update prompt version metadata from their organization'
    ) THEN
        CREATE POLICY "Users can update prompt version metadata from their organization"
            ON prompt_version_metadata
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

COMMENT ON TABLE prompt_version_metadata IS 'Canonical version-level attribution and summaries for org-scoped prompt versions';
