-- Migration: Add mention_channel columns to slack_integrations
-- Date: 2026-01-16
-- Description: Adds mention_channel_id and mention_channel_name to support
--              multiple organizations sharing the same Slack workspace,
--              with each org listening to @mentions in a specific channel.

-- ============================================================================
-- ADD COLUMNS
-- ============================================================================

-- Channel for @mention queries (which channel triggers org-specific queries)
ALTER TABLE slack_integrations
ADD COLUMN IF NOT EXISTS mention_channel_id VARCHAR(50);

ALTER TABLE slack_integrations
ADD COLUMN IF NOT EXISTS mention_channel_name TEXT;

-- ============================================================================
-- INDEX
-- ============================================================================

-- Fast lookup by team_id + mention_channel_id (for multi-org workspaces)
CREATE INDEX IF NOT EXISTS ix_slack_integrations_team_mention_channel
    ON slack_integrations(slack_team_id, mention_channel_id)
    WHERE mention_channel_id IS NOT NULL;

-- ============================================================================
-- COMMENTS
-- ============================================================================
COMMENT ON COLUMN slack_integrations.mention_channel_id IS 'Slack channel ID where @mentions trigger queries for this org (enables multi-org workspaces)';
COMMENT ON COLUMN slack_integrations.mention_channel_name IS 'Display name of the mention channel';
