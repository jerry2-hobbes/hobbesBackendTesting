-- Migration: Create session_diagnostics table
-- Date: 2026-01-30
-- Description: Store session tracking/attribution fields in session_diagnostics (1:1 with session_recordings)

-- ============================================================================
-- CREATE TABLE
-- ============================================================================

CREATE TABLE IF NOT EXISTS session_diagnostics (
    session_recording_id UUID PRIMARY KEY REFERENCES session_recordings(id) ON DELETE CASCADE,
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,

    utm_source TEXT,
    utm_medium TEXT,
    utm_campaign TEXT,
    utm_term TEXT,
    utm_content TEXT,
    gclid TEXT,
    fbclid TEXT,
    msclkid TEXT,
    ttclid TEXT,
    referrer_url TEXT,
    landing_page_url TEXT,
    device TEXT,
    browser TEXT,
    os TEXT,
    user_agent TEXT,
    geo_country TEXT,
    geo_region TEXT,
    geo_city TEXT
);

CREATE INDEX IF NOT EXISTS idx_session_diagnostics_org_id ON session_diagnostics(organization_id);

-- ============================================================================
-- RLS
-- ============================================================================

ALTER TABLE session_diagnostics ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view diagnostics for their org" ON session_diagnostics
    FOR SELECT USING (organization_id IN (
        SELECT organization_id FROM organization_members WHERE user_id = auth.uid()
    ));

CREATE POLICY "Service role can manage diagnostics" ON session_diagnostics
    FOR ALL USING (true);

