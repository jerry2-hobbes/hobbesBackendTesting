-- Migration: Link assets to interviewers instead of sessions
-- Date: 2026-02-13
-- Description: Replace session_id with interviewer_id on onboarding_interviewer_assets.
--              Assets now belong to the interviewer (link entity), not individual sessions.
--              Also adds 'pdf' as a valid asset_type.

-- ============================================================================
-- 1. ADD interviewer_id COLUMN
-- ============================================================================
ALTER TABLE onboarding_interviewer_assets
    ADD COLUMN IF NOT EXISTS interviewer_id UUID REFERENCES onboarding_interviewers(id) ON DELETE CASCADE;

-- ============================================================================
-- 2. DROP RLS POLICIES that reference session_id
-- ============================================================================
DROP POLICY IF EXISTS "Users can view assets from their organization sessions" ON onboarding_interviewer_assets;
DROP POLICY IF EXISTS "Users can create assets for their organization sessions" ON onboarding_interviewer_assets;
DROP POLICY IF EXISTS "Users can update assets from their organization sessions" ON onboarding_interviewer_assets;
DROP POLICY IF EXISTS "Users can delete assets from their organization sessions" ON onboarding_interviewer_assets;

-- ============================================================================
-- 3. DROP session_id COLUMN
-- ============================================================================
ALTER TABLE onboarding_interviewer_assets
    DROP CONSTRAINT IF EXISTS onboarding_interviewer_assets_session_id_fkey;
ALTER TABLE onboarding_interviewer_assets
    DROP COLUMN IF EXISTS session_id;

DROP INDEX IF EXISTS idx_onboarding_assets_session;

-- ============================================================================
-- 4. UPDATE asset_type CHECK CONSTRAINT (add 'pdf')
-- ============================================================================
ALTER TABLE onboarding_interviewer_assets
    DROP CONSTRAINT IF EXISTS onboarding_interviewer_assets_asset_type_check;
ALTER TABLE onboarding_interviewer_assets
    ADD CONSTRAINT onboarding_interviewer_assets_asset_type_check
    CHECK (asset_type IN ('sales_deck', 'video', 'url', 'pdf'));

-- ============================================================================
-- 5. ADD INDEXES
-- ============================================================================
CREATE INDEX IF NOT EXISTS idx_onboarding_assets_interviewer
    ON onboarding_interviewer_assets(interviewer_id);

-- ============================================================================
-- 6. CLEAN UP orphaned rows and MAKE interviewer_id NOT NULL
-- ============================================================================
-- Delete rows from the old session-based flow that have no interviewer_id.
DELETE FROM onboarding_interviewer_assets WHERE interviewer_id IS NULL;

ALTER TABLE onboarding_interviewer_assets
    ALTER COLUMN interviewer_id SET NOT NULL;

-- ============================================================================
-- 7. RECREATE RLS POLICIES using interviewer_id
-- ============================================================================
CREATE POLICY "Users can view assets from their organization interviewers"
    ON onboarding_interviewer_assets
    FOR SELECT
    USING (
        EXISTS (
            SELECT 1 FROM onboarding_interviewers i
            WHERE i.id = onboarding_interviewer_assets.interviewer_id
              AND i.organization_id = public.get_user_organization_id()
        )
    );

CREATE POLICY "Users can create assets for their organization interviewers"
    ON onboarding_interviewer_assets
    FOR INSERT
    WITH CHECK (
        EXISTS (
            SELECT 1 FROM onboarding_interviewers i
            WHERE i.id = onboarding_interviewer_assets.interviewer_id
              AND i.organization_id = public.get_user_organization_id()
        )
    );

CREATE POLICY "Users can update assets from their organization interviewers"
    ON onboarding_interviewer_assets
    FOR UPDATE
    USING (
        EXISTS (
            SELECT 1 FROM onboarding_interviewers i
            WHERE i.id = onboarding_interviewer_assets.interviewer_id
              AND i.organization_id = public.get_user_organization_id()
        )
    )
    WITH CHECK (
        EXISTS (
            SELECT 1 FROM onboarding_interviewers i
            WHERE i.id = onboarding_interviewer_assets.interviewer_id
              AND i.organization_id = public.get_user_organization_id()
        )
    );

CREATE POLICY "Users can delete assets from their organization interviewers"
    ON onboarding_interviewer_assets
    FOR DELETE
    USING (
        EXISTS (
            SELECT 1 FROM onboarding_interviewers i
            WHERE i.id = onboarding_interviewer_assets.interviewer_id
              AND i.organization_id = public.get_user_organization_id()
        )
    );
