-- Migration: Create themes table
-- Date: 2025-10-10
-- Description: Add themes table for organization-scoped visual configurations

CREATE TABLE IF NOT EXISTS themes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    name TEXT NOT NULL,
    styles JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),

    -- Indexes for performance
    CONSTRAINT themes_name_not_empty CHECK (char_length(name) > 0)
);

-- Create indexes
CREATE INDEX IF NOT EXISTS idx_themes_organization_id ON themes(organization_id);
CREATE INDEX IF NOT EXISTS idx_themes_created_by_user_id ON themes(created_by_user_id);
CREATE INDEX IF NOT EXISTS idx_themes_updated_at ON themes(updated_at DESC);

-- Add trigger to automatically update updated_at
CREATE OR REPLACE FUNCTION update_themes_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS themes_updated_at_trigger ON themes;

CREATE TRIGGER themes_updated_at_trigger
    BEFORE UPDATE ON themes
    FOR EACH ROW
    EXECUTE FUNCTION update_themes_updated_at();

-- Comments
COMMENT ON TABLE themes IS 'Organization-scoped visual theme configurations for agents';
COMMENT ON COLUMN themes.organization_id IS 'Organization that owns this theme';
COMMENT ON COLUMN themes.created_by_user_id IS 'User who created this theme';
COMMENT ON COLUMN themes.name IS 'Display name for the theme';
COMMENT ON COLUMN themes.styles IS 'Theme configuration as JSON (colors, fonts, etc.)';
