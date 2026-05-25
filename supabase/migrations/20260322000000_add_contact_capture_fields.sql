ALTER TABLE sales_agents
    ADD COLUMN IF NOT EXISTS lead_capture_name TEXT NOT NULL DEFAULT 'hidden',
    ADD COLUMN IF NOT EXISTS lead_capture_email TEXT NOT NULL DEFAULT 'required',
    ADD COLUMN IF NOT EXISTS lead_capture_phone TEXT NOT NULL DEFAULT 'hidden',
    ADD COLUMN IF NOT EXISTS lead_capture_business TEXT NOT NULL DEFAULT 'hidden';

ALTER TABLE onboarding_agent_templates
    ADD COLUMN IF NOT EXISTS lead_capture_name TEXT NOT NULL DEFAULT 'hidden',
    ADD COLUMN IF NOT EXISTS lead_capture_email TEXT NOT NULL DEFAULT 'required',
    ADD COLUMN IF NOT EXISTS lead_capture_phone TEXT NOT NULL DEFAULT 'hidden',
    ADD COLUMN IF NOT EXISTS lead_capture_business TEXT NOT NULL DEFAULT 'hidden';

ALTER TABLE session_recordings
    ADD COLUMN IF NOT EXISTS name TEXT,
    ADD COLUMN IF NOT EXISTS phone TEXT,
    ADD COLUMN IF NOT EXISTS business TEXT;

ALTER TABLE people_profiles
    ADD COLUMN IF NOT EXISTS name TEXT,
    ADD COLUMN IF NOT EXISTS phone TEXT,
    ADD COLUMN IF NOT EXISTS business TEXT;
