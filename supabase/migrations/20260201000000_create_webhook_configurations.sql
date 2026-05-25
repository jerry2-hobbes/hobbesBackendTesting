-- Migration: Webhook configurations + Slack active session filter
-- Date: 2026-02-01
-- Description: Creates webhook_configurations table and adds notify_on_active_session to slack_integrations

-- ============================================================================
-- TABLE: webhook_configurations
-- ============================================================================
CREATE TABLE IF NOT EXISTS webhook_configurations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Organization link (many-to-one: multiple webhooks per org)
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,

    -- Webhook endpoint config
    name TEXT,                          -- e.g. "CRM Sync", "Zapier Lead Alert"
    url TEXT NOT NULL,                  -- Webhook endpoint URL
    secret TEXT,                        -- HMAC-SHA256 signing secret
    enabled BOOLEAN NOT NULL DEFAULT TRUE,

    -- Notification filters (OR logic — fires if ANY enabled filter matches)
    notify_on_active_session BOOLEAN NOT NULL DEFAULT TRUE,
    notify_on_booked BOOLEAN NOT NULL DEFAULT TRUE,
    notify_on_qualified BOOLEAN NOT NULL DEFAULT TRUE,

    -- Timestamps
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============================================================================
-- INDEXES
-- ============================================================================

-- Fast lookup by organization
CREATE INDEX IF NOT EXISTS idx_webhook_configurations_org_id
    ON webhook_configurations(organization_id);

-- For delivery: only enabled webhooks
CREATE INDEX IF NOT EXISTS idx_webhook_configurations_enabled
    ON webhook_configurations(organization_id, enabled)
    WHERE enabled = TRUE;

-- ============================================================================
-- TRIGGER: Auto-update updated_at timestamp
-- ============================================================================
CREATE OR REPLACE FUNCTION update_webhook_configurations_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trigger_webhook_configurations_updated_at
    BEFORE UPDATE ON webhook_configurations
    FOR EACH ROW
    EXECUTE FUNCTION update_webhook_configurations_updated_at();

-- ============================================================================
-- RLS (Row Level Security)
-- ============================================================================
ALTER TABLE webhook_configurations ENABLE ROW LEVEL SECURITY;

-- Policy: Users can view webhook configurations for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'webhook_configurations'
          AND policyname = 'Users can view webhook configurations for their organization'
    ) THEN
        CREATE POLICY "Users can view webhook configurations for their organization"
            ON webhook_configurations
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can create webhook configurations for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'webhook_configurations'
          AND policyname = 'Users can create webhook configurations for their organization'
    ) THEN
        CREATE POLICY "Users can create webhook configurations for their organization"
            ON webhook_configurations
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can update webhook configurations for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'webhook_configurations'
          AND policyname = 'Users can update webhook configurations for their organization'
    ) THEN
        CREATE POLICY "Users can update webhook configurations for their organization"
            ON webhook_configurations
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can delete webhook configurations for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'webhook_configurations'
          AND policyname = 'Users can delete webhook configurations for their organization'
    ) THEN
        CREATE POLICY "Users can delete webhook configurations for their organization"
            ON webhook_configurations
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ============================================================================
-- COMMENTS
-- ============================================================================
COMMENT ON TABLE webhook_configurations IS 'Webhook endpoint configurations for organizations - supports multiple webhooks per org with filter-based delivery';
COMMENT ON COLUMN webhook_configurations.secret IS 'HMAC-SHA256 signing secret for payload verification';
COMMENT ON COLUMN webhook_configurations.notify_on_active_session IS 'Fire webhook when session_status is active (2+ user messages)';
COMMENT ON COLUMN webhook_configurations.notify_on_booked IS 'Fire webhook when booked_status is booked';
COMMENT ON COLUMN webhook_configurations.notify_on_qualified IS 'Fire webhook when qualification_status is qualified';

-- ============================================================================
-- ALTER: Add active session filter to slack_integrations
-- ============================================================================

ALTER TABLE slack_integrations
ADD COLUMN IF NOT EXISTS notify_on_active_session BOOLEAN NOT NULL DEFAULT FALSE;

COMMENT ON COLUMN slack_integrations.notify_on_active_session IS 'Fire Slack notification when session_status is active (2+ user messages)';
