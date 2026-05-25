-- ============================================================================
-- Add start_url column to onboarding_flows table
-- ============================================================================
-- This migration adds a start_url field to track the initial URL for
-- browser automation onboarding flows
-- ============================================================================

-- Add start_url column to onboarding_flows
ALTER TABLE onboarding_flows
ADD COLUMN IF NOT EXISTS start_url TEXT;

-- Add comment to document the field
COMMENT ON COLUMN onboarding_flows.start_url IS 'Initial URL to open when starting browser automation for this flow';

-- Create index for flows with start_url (for browser automation flows)
CREATE INDEX IF NOT EXISTS idx_onboarding_flows_start_url ON onboarding_flows(organization_id, start_url) WHERE start_url IS NOT NULL;
