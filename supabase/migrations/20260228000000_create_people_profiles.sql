-- Migration: Create People Profiles Table
-- Description: Person-level aggregated data for the People section
-- Date: 2026-02-28

BEGIN;

CREATE TABLE IF NOT EXISTS people_profiles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    email TEXT NOT NULL,

    -- Aggregated metrics (updated after each session analysis)
    total_sessions INT NOT NULL DEFAULT 0,
    last_seen_at TIMESTAMPTZ,
    first_seen_at TIMESTAMPTZ,
    total_time_spent_seconds INT DEFAULT 0,

    -- Attribution
    first_source TEXT,
    last_source TEXT,
    last_location TEXT,

    -- Person-level status (derived from latest session, overridable)
    qualification_status TEXT,
    updated_qualification_status TEXT,
    buying_intent TEXT,

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),

    -- One profile per email per org
    UNIQUE(organization_id, email)
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_people_profiles_org_id ON people_profiles(organization_id);
CREATE INDEX IF NOT EXISTS idx_people_profiles_last_seen ON people_profiles(last_seen_at DESC);
CREATE INDEX IF NOT EXISTS idx_people_profiles_intent ON people_profiles(buying_intent);
CREATE INDEX IF NOT EXISTS idx_people_profiles_qualification ON people_profiles(qualification_status);

-- Index on session_recordings for efficient person-level session lookups
CREATE INDEX IF NOT EXISTS idx_session_recordings_org_email ON session_recordings(organization_id, email);

-- updated_at trigger
CREATE OR REPLACE FUNCTION update_people_profiles_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER update_people_profiles_updated_at
    BEFORE UPDATE ON people_profiles
    FOR EACH ROW
    EXECUTE FUNCTION update_people_profiles_updated_at();

-- Backfill from existing session data
-- Uses a CTE for base aggregation, then LATERAL joins for correlated lookups
WITH base AS (
    SELECT
        sr.organization_id AS org_id,
        LOWER(TRIM(sr.email)) AS norm_email,
        COUNT(sr.id) AS total_sessions,
        MIN(COALESCE(sr.start_time, sr.created_at)) AS first_seen_at,
        MAX(COALESCE(sr.start_time, sr.created_at)) AS last_seen_at,
        COALESCE(SUM(sr.audio_duration_seconds), 0)::INT AS total_time_spent_seconds
    FROM session_recordings sr
    WHERE sr.email IS NOT NULL
      AND TRIM(sr.email) != ''
    GROUP BY sr.organization_id, LOWER(TRIM(sr.email))
)
INSERT INTO people_profiles (
    organization_id,
    email,
    total_sessions,
    first_seen_at,
    last_seen_at,
    total_time_spent_seconds,
    first_source,
    last_source,
    last_location,
    qualification_status,
    buying_intent
)
SELECT
    b.org_id,
    b.norm_email,
    b.total_sessions,
    b.first_seen_at,
    b.last_seen_at,
    b.total_time_spent_seconds,
    fs.utm_source,
    ls.utm_source,
    ls.location,
    ls.qualification_status,
    bi.buying_intent
FROM base b
LEFT JOIN LATERAL (
    SELECT sd.utm_source
    FROM session_diagnostics sd
    JOIN session_recordings sr ON sr.id = sd.session_recording_id
    WHERE LOWER(TRIM(sr.email)) = b.norm_email
      AND sr.organization_id = b.org_id
    ORDER BY sr.created_at ASC
    LIMIT 1
) fs ON true
LEFT JOIN LATERAL (
    SELECT
        sd.utm_source,
        CONCAT_WS(', ', NULLIF(sd.geo_city, ''), NULLIF(sd.geo_country, '')) AS location,
        sss.qualification_status
    FROM session_recordings sr
    LEFT JOIN session_diagnostics sd ON sd.session_recording_id = sr.id
    LEFT JOIN session_sales_summary sss ON sss.session_recording_id = sr.id
    WHERE LOWER(TRIM(sr.email)) = b.norm_email
      AND sr.organization_id = b.org_id
    ORDER BY sr.created_at DESC
    LIMIT 1
) ls ON true
LEFT JOIN LATERAL (
    SELECT sss.buying_intent
    FROM session_sales_summary sss
    JOIN session_recordings sr ON sr.id = sss.session_recording_id
    WHERE LOWER(TRIM(sr.email)) = b.norm_email
      AND sr.organization_id = b.org_id
    ORDER BY CASE sss.buying_intent
        WHEN 'high' THEN 1
        WHEN 'medium' THEN 2
        WHEN 'low' THEN 3
        ELSE 4
    END ASC
    LIMIT 1
) bi ON true
ON CONFLICT (organization_id, email) DO NOTHING;

COMMIT;
