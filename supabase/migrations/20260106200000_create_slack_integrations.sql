-- Migration: Create slack_integrations table for Slack bot integration
-- Date: 2026-01-06
-- Description: Stores Slack workspace OAuth tokens and notification configuration per organization

-- ============================================================================
-- TABLE: slack_integrations
-- ============================================================================
CREATE TABLE IF NOT EXISTS slack_integrations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Organization link (one-to-one)
    organization_id UUID NOT NULL UNIQUE REFERENCES organizations(id) ON DELETE CASCADE,

    -- Slack workspace info
    slack_team_id VARCHAR(50) NOT NULL,  -- T01234567
    slack_team_name TEXT,

    -- OAuth tokens
    bot_token TEXT NOT NULL,  -- xoxb-... (consider encryption at app layer)
    bot_user_id VARCHAR(50),  -- U01234567

    -- Notification channel
    notification_channel_id VARCHAR(50),  -- C01234567
    notification_channel_name TEXT,

    -- Notification triggers (configurable per org)
    notify_on_qualified BOOLEAN NOT NULL DEFAULT TRUE,
    notify_on_booked BOOLEAN NOT NULL DEFAULT TRUE,
    notify_on_high_intent BOOLEAN NOT NULL DEFAULT FALSE,
    notify_on_all_calls BOOLEAN NOT NULL DEFAULT FALSE,

    -- Digest configuration
    digest_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    digest_frequency VARCHAR(20) NOT NULL DEFAULT 'daily',  -- 'daily' | 'weekly'
    digest_channel_id VARCHAR(50),
    digest_channel_name TEXT,
    digest_time_utc VARCHAR(5) NOT NULL DEFAULT '09:00',  -- HH:MM
    digest_day_of_week VARCHAR(10),  -- 'monday' for weekly

    -- Metadata
    installed_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============================================================================
-- INDEXES
-- ============================================================================

-- Fast lookup by Slack team ID (for incoming events)
CREATE INDEX IF NOT EXISTS ix_slack_integrations_team_id
    ON slack_integrations(slack_team_id);

-- For digest scheduler job
CREATE INDEX IF NOT EXISTS ix_slack_integrations_digest
    ON slack_integrations(digest_enabled, digest_time_utc)
    WHERE digest_enabled = TRUE;

-- ============================================================================
-- TRIGGER: Auto-update updated_at timestamp
-- ============================================================================
CREATE OR REPLACE FUNCTION update_slack_integrations_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trigger_slack_integrations_updated_at
    BEFORE UPDATE ON slack_integrations
    FOR EACH ROW
    EXECUTE FUNCTION update_slack_integrations_updated_at();

-- ============================================================================
-- RLS (Row Level Security)
-- ============================================================================
ALTER TABLE slack_integrations ENABLE ROW LEVEL SECURITY;

-- Policy: Users can view Slack integration for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'slack_integrations'
          AND policyname = 'Users can view Slack integration for their organization'
    ) THEN
        CREATE POLICY "Users can view Slack integration for their organization"
            ON slack_integrations
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can create Slack integration for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'slack_integrations'
          AND policyname = 'Users can create Slack integration for their organization'
    ) THEN
        CREATE POLICY "Users can create Slack integration for their organization"
            ON slack_integrations
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can update Slack integration for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'slack_integrations'
          AND policyname = 'Users can update Slack integration for their organization'
    ) THEN
        CREATE POLICY "Users can update Slack integration for their organization"
            ON slack_integrations
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can delete Slack integration for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'slack_integrations'
          AND policyname = 'Users can delete Slack integration for their organization'
    ) THEN
        CREATE POLICY "Users can delete Slack integration for their organization"
            ON slack_integrations
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ============================================================================
-- COMMENTS
-- ============================================================================
COMMENT ON TABLE slack_integrations IS 'Slack workspace integrations for organizations - stores OAuth tokens and notification preferences';
COMMENT ON COLUMN slack_integrations.bot_token IS 'Slack bot token (xoxb-...) for API calls - encrypted at application layer';
COMMENT ON COLUMN slack_integrations.digest_time_utc IS 'Time to send daily/weekly digest in UTC (HH:MM format)';
