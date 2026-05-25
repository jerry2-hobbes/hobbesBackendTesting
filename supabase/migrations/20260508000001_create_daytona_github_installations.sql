-- Migration: Create Daytona GitHub installations
-- Date: 2026-04-28
-- Description: Stores organization-scoped GitHub App installation metadata
--              used to list repos and mint short-lived clone tokens.

BEGIN;

CREATE TABLE IF NOT EXISTS daytona_github_installations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,

    installation_id TEXT NOT NULL,
    account_login TEXT,
    account_type TEXT,
    account_id TEXT,
    repository_selection TEXT,
    permissions_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT daytona_github_installations_org_installation_unique
        UNIQUE (organization_id, installation_id)
);

CREATE INDEX IF NOT EXISTS idx_daytona_github_installations_org_updated
    ON daytona_github_installations(organization_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_daytona_github_installations_installation
    ON daytona_github_installations(installation_id);
CREATE INDEX IF NOT EXISTS idx_daytona_github_installations_account
    ON daytona_github_installations(account_login)
    WHERE account_login IS NOT NULL;

CREATE OR REPLACE FUNCTION update_daytona_github_installations_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trigger_daytona_github_installations_updated_at
    ON daytona_github_installations;

CREATE TRIGGER trigger_daytona_github_installations_updated_at
    BEFORE UPDATE ON daytona_github_installations
    FOR EACH ROW
    EXECUTE FUNCTION update_daytona_github_installations_updated_at();

ALTER TABLE daytona_github_installations ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'daytona_github_installations'
          AND policyname = 'Users can view Daytona GitHub installations from their organization'
    ) THEN
        CREATE POLICY "Users can view Daytona GitHub installations from their organization"
            ON daytona_github_installations
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'daytona_github_installations'
          AND policyname = 'Users can create Daytona GitHub installations for their organization'
    ) THEN
        CREATE POLICY "Users can create Daytona GitHub installations for their organization"
            ON daytona_github_installations
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'daytona_github_installations'
          AND policyname = 'Users can update Daytona GitHub installations from their organization'
    ) THEN
        CREATE POLICY "Users can update Daytona GitHub installations from their organization"
            ON daytona_github_installations
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

COMMENT ON TABLE daytona_github_installations IS 'Organization-scoped GitHub App installations for repo demo setup.';
COMMENT ON COLUMN daytona_github_installations.installation_id IS 'GitHub App installation id used to mint short-lived installation tokens.';
COMMENT ON COLUMN daytona_github_installations.permissions_json IS 'GitHub App permissions reported for this installation. No access tokens are stored here.';
COMMENT ON COLUMN daytona_github_installations.metadata_json IS 'Non-sensitive installation metadata captured during setup.';

COMMIT;
