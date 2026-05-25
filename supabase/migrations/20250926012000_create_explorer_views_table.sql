-- Create explorer_views table for saving user's custom views
CREATE TABLE IF NOT EXISTS explorer_views (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Ownership
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    created_by UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,

    -- View metadata
    name VARCHAR(255) NOT NULL,
    description TEXT,
    view_type VARCHAR(50) NOT NULL DEFAULT 'sessions', -- sessions, users, etc.
    is_default BOOLEAN DEFAULT FALSE,
    is_shared BOOLEAN DEFAULT FALSE, -- Whether shared with organization

    -- View configuration (JSON)
    filters JSONB DEFAULT '[]'::jsonb, -- Array of filter objects
    sorts JSONB DEFAULT '[]'::jsonb, -- Array of sort objects
    columns JSONB NOT NULL DEFAULT '[]'::jsonb, -- Array of enabled column names

    -- Additional settings
    settings JSONB, -- Any additional view settings

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    last_used_at TIMESTAMPTZ
);

-- Create indexes for better query performance
CREATE INDEX idx_explorer_views_org_user ON explorer_views(organization_id, created_by);
CREATE INDEX idx_explorer_views_org_shared ON explorer_views(organization_id, is_shared) WHERE is_shared = TRUE;
CREATE INDEX idx_explorer_views_view_type ON explorer_views(view_type);
CREATE INDEX idx_explorer_views_last_used ON explorer_views(last_used_at DESC NULLS LAST);

-- Create unique index to ensure only one default view per user and view type
CREATE UNIQUE INDEX idx_explorer_views_unique_default
ON explorer_views(organization_id, created_by, view_type)
WHERE is_default = TRUE;

-- Add comments for documentation
COMMENT ON TABLE explorer_views IS 'Stores saved view configurations for the session/user explorer';
COMMENT ON COLUMN explorer_views.view_type IS 'Type of explorer view (sessions, users, etc.)';
COMMENT ON COLUMN explorer_views.is_default IS 'Whether this is the default view for the user';
COMMENT ON COLUMN explorer_views.is_shared IS 'Whether this view is shared with the entire organization';
COMMENT ON COLUMN explorer_views.filters IS 'JSON array of filter configurations';
COMMENT ON COLUMN explorer_views.sorts IS 'JSON array of sort configurations';
COMMENT ON COLUMN explorer_views.columns IS 'JSON array of enabled column names';
COMMENT ON COLUMN explorer_views.settings IS 'Additional view settings (e.g., row height, density)';

-- Create trigger to update updated_at timestamp
CREATE OR REPLACE FUNCTION update_explorer_views_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER explorer_views_updated_at_trigger
    BEFORE UPDATE ON explorer_views
    FOR EACH ROW
    EXECUTE FUNCTION update_explorer_views_updated_at();