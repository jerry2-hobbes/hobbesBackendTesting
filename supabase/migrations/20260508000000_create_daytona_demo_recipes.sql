-- Migration: Create Daytona demo recipes
-- Date: 2026-04-28
-- Description: Stores verified repo launch recipes for repeatable
--              Daytona-backed product demo sandboxes.

BEGIN;

-- ============================================================================
-- TABLE: daytona_demo_recipes
-- ============================================================================
CREATE TABLE IF NOT EXISTS daytona_demo_recipes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,

    name TEXT NOT NULL,
    repo_provider TEXT NOT NULL DEFAULT 'github',
    repo_url TEXT NOT NULL,
    repo_full_name TEXT,
    github_installation_id TEXT,
    github_repository_id TEXT,
    branch TEXT,
    root_dir TEXT,
    package_manager TEXT NOT NULL DEFAULT 'npm',

    config_json JSONB NOT NULL,
    env_template_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    demo_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,

    status TEXT NOT NULL DEFAULT 'draft',
    last_verified_at TIMESTAMPTZ,
    verified_commit_sha TEXT,
    verified_branch TEXT,
    last_sandbox_id TEXT,
    last_preview_url TEXT,
    last_launch_metadata_json JSONB,
    last_error TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT daytona_demo_recipes_package_manager_check
        CHECK (package_manager IN ('npm', 'pnpm', 'yarn')),
    CONSTRAINT daytona_demo_recipes_repo_provider_check
        CHECK (repo_provider IN ('github')),
    CONSTRAINT daytona_demo_recipes_status_check
        CHECK (status IN ('draft', 'verifying', 'verified', 'failed'))
);

CREATE INDEX IF NOT EXISTS idx_daytona_demo_recipes_org_updated
    ON daytona_demo_recipes(organization_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_daytona_demo_recipes_org_status
    ON daytona_demo_recipes(organization_id, status);
CREATE INDEX IF NOT EXISTS idx_daytona_demo_recipes_github_repo
    ON daytona_demo_recipes(github_repository_id)
    WHERE github_repository_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_daytona_demo_recipes_verified_commit
    ON daytona_demo_recipes(verified_commit_sha)
    WHERE verified_commit_sha IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_daytona_demo_recipes_last_sandbox
    ON daytona_demo_recipes(last_sandbox_id)
    WHERE last_sandbox_id IS NOT NULL;

-- ============================================================================
-- TRIGGER: Auto-update updated_at timestamp
-- ============================================================================
CREATE OR REPLACE FUNCTION update_daytona_demo_recipes_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trigger_daytona_demo_recipes_updated_at
    ON daytona_demo_recipes;

CREATE TRIGGER trigger_daytona_demo_recipes_updated_at
    BEFORE UPDATE ON daytona_demo_recipes
    FOR EACH ROW
    EXECUTE FUNCTION update_daytona_demo_recipes_updated_at();

-- ============================================================================
-- RLS
-- ============================================================================
ALTER TABLE daytona_demo_recipes ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'daytona_demo_recipes'
          AND policyname = 'Users can view Daytona demo recipes from their organization'
    ) THEN
        CREATE POLICY "Users can view Daytona demo recipes from their organization"
            ON daytona_demo_recipes
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'daytona_demo_recipes'
          AND policyname = 'Users can create Daytona demo recipes for their organization'
    ) THEN
        CREATE POLICY "Users can create Daytona demo recipes for their organization"
            ON daytona_demo_recipes
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'daytona_demo_recipes'
          AND policyname = 'Users can update Daytona demo recipes from their organization'
    ) THEN
        CREATE POLICY "Users can update Daytona demo recipes from their organization"
            ON daytona_demo_recipes
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'daytona_demo_recipes'
          AND policyname = 'Users can delete Daytona demo recipes from their organization'
    ) THEN
        CREATE POLICY "Users can delete Daytona demo recipes from their organization"
            ON daytona_demo_recipes
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ============================================================================
-- COMMENTS
-- ============================================================================
COMMENT ON TABLE daytona_demo_recipes IS 'Verified repo launch recipes for repeatable Daytona-backed product demos.';
COMMENT ON COLUMN daytona_demo_recipes.config_json IS 'Parsed hobbes.config.ts-compatible launch config.';
COMMENT ON COLUMN daytona_demo_recipes.env_template_json IS 'Non-sensitive environment variable template merged into config env at verification/launch time. Store secret references elsewhere.';
COMMENT ON COLUMN daytona_demo_recipes.demo_json IS 'Demo metadata such as login URL and seeded demo credentials.';
COMMENT ON COLUMN daytona_demo_recipes.metadata_json IS 'Additional setup notes, analysis metadata, or future GitHub installation/repo metadata.';
COMMENT ON COLUMN daytona_demo_recipes.last_launch_metadata_json IS 'Latest verification launch report including sandbox, service, setup-agent, and timing metadata.';
COMMENT ON COLUMN daytona_demo_recipes.github_installation_id IS 'GitHub App installation id used to mint short-lived clone tokens.';
COMMENT ON COLUMN daytona_demo_recipes.github_repository_id IS 'Stable GitHub repository id for the selected customer repo.';
COMMENT ON COLUMN daytona_demo_recipes.verified_commit_sha IS 'Git commit SHA that was last successfully verified for this recipe.';

COMMIT;
