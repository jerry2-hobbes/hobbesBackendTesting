-- Migration: Add cache table for AI-enriched column values
-- Created: 2025-10-08
-- Stores computed enrichment values with TTL-based expiration

-- Create the enriched values cache table
CREATE TABLE IF NOT EXISTS explorer_enriched_values (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL,
    view_id UUID NOT NULL REFERENCES explorer_views(id) ON DELETE CASCADE,
    entity_id UUID NOT NULL, -- session_id or user_id
    column_key TEXT NOT NULL,
    enriched_value JSONB NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ, -- NULL = never expires
    enrichment_config_hash TEXT NOT NULL, -- hash of enrichment config to detect changes

    -- Ensure one cached value per view/entity/column combination
    CONSTRAINT unique_enriched_value UNIQUE(view_id, entity_id, column_key)
);

-- Add indexes for performance
CREATE INDEX IF NOT EXISTS idx_enriched_values_lookup
ON explorer_enriched_values(view_id, entity_id);

CREATE INDEX IF NOT EXISTS idx_enriched_values_column
ON explorer_enriched_values(view_id, column_key);

CREATE INDEX IF NOT EXISTS idx_enriched_values_expiry
ON explorer_enriched_values(expires_at)
WHERE expires_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_enriched_values_computed_at
ON explorer_enriched_values(computed_at DESC);

-- Add comments for documentation
COMMENT ON TABLE explorer_enriched_values IS 'Cache table for AI-enriched column values per view with TTL-based expiration';
COMMENT ON COLUMN explorer_enriched_values.view_id IS 'The explorer view this enrichment belongs to';
COMMENT ON COLUMN explorer_enriched_values.entity_id IS 'ID of the session or user this value belongs to';
COMMENT ON COLUMN explorer_enriched_values.column_key IS 'Unique identifier of the enrichment column';
COMMENT ON COLUMN explorer_enriched_values.enriched_value IS 'The computed enrichment value (can be any JSON type)';
COMMENT ON COLUMN explorer_enriched_values.computed_at IS 'When this value was computed';
COMMENT ON COLUMN explorer_enriched_values.expires_at IS 'When this value should be recomputed (NULL = never expires)';
COMMENT ON COLUMN explorer_enriched_values.enrichment_config_hash IS 'Hash of enrichment config to detect when column definition changes';

-- Create a function to clean up expired values
CREATE OR REPLACE FUNCTION cleanup_expired_enriched_values()
RETURNS INTEGER
LANGUAGE plpgsql
AS $$
DECLARE
    deleted_count INTEGER;
BEGIN
    DELETE FROM explorer_enriched_values
    WHERE expires_at IS NOT NULL
      AND expires_at < NOW();

    GET DIAGNOSTICS deleted_count = ROW_COUNT;
    RETURN deleted_count;
END;
$$;

COMMENT ON FUNCTION cleanup_expired_enriched_values() IS 'Removes expired enriched values from cache. Can be called periodically via cron job.';
