-- Add detail tables for explorer views
-- These tables store column configurations, filters, and sort orders for each view

-- Create explorer_view_columns table
CREATE TABLE IF NOT EXISTS explorer_view_columns (
    view_id UUID NOT NULL REFERENCES explorer_views(id) ON DELETE CASCADE,
    column_key TEXT NOT NULL,
    position INTEGER NOT NULL,
    width INTEGER,
    visible BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (view_id, column_key)
);

-- Add unique constraint on view_id and column_key
ALTER TABLE explorer_view_columns ADD CONSTRAINT unique_view_column UNIQUE (view_id, column_key);

-- Add index for position ordering
CREATE INDEX idx_explorer_view_columns_position ON explorer_view_columns(view_id, position);

-- Create enum for filter operators
CREATE TYPE filter_operator AS ENUM ('eq', 'neq', 'gt', 'gte', 'lt', 'lte', 'contains', 'not_contains', 'starts_with', 'ends_with', 'in', 'not_in', 'is_null', 'is_not_null');

-- Create explorer_view_filters table
CREATE TABLE IF NOT EXISTS explorer_view_filters (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    view_id UUID NOT NULL REFERENCES explorer_views(id) ON DELETE CASCADE,
    facet_key TEXT NOT NULL,
    op filter_operator NOT NULL,
    value JSONB,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Add index on view_id and facet_key for filter lookups
CREATE INDEX idx_explorer_view_filters_facet ON explorer_view_filters(view_id, facet_key);

-- Create enum for sort direction
CREATE TYPE sort_direction AS ENUM ('asc', 'desc');

-- Create explorer_view_sorts table
CREATE TABLE IF NOT EXISTS explorer_view_sorts (
    view_id UUID NOT NULL REFERENCES explorer_views(id) ON DELETE CASCADE,
    column_key TEXT NOT NULL,
    direction sort_direction NOT NULL,
    priority INTEGER NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (view_id, column_key)
);

-- Add unique constraint on view_id and priority to ensure no duplicate priorities
ALTER TABLE explorer_view_sorts ADD CONSTRAINT unique_view_sort_priority UNIQUE (view_id, priority);

-- Add constraints to explorer_views table for unique views
ALTER TABLE explorer_views
    ADD CONSTRAINT unique_view_name UNIQUE (organization_id, created_by, name);

-- Add partial unique constraint for default views (only one default per type per user per org)
CREATE UNIQUE INDEX unique_default_view
    ON explorer_views (organization_id, created_by, view_type)
    WHERE is_default = true;

-- Enable Row Level Security
ALTER TABLE explorer_view_columns ENABLE ROW LEVEL SECURITY;
ALTER TABLE explorer_view_filters ENABLE ROW LEVEL SECURITY;
ALTER TABLE explorer_view_sorts ENABLE ROW LEVEL SECURITY;

-- RLS policies for explorer_view_columns
CREATE POLICY "Users can view columns for their org's views" ON explorer_view_columns
    FOR SELECT USING (
        view_id IN (
            SELECT id FROM explorer_views
            WHERE organization_id IN (
                SELECT organization_id FROM users WHERE id = auth.uid()
            )
        )
    );

CREATE POLICY "Users can manage columns for views they created" ON explorer_view_columns
    FOR ALL USING (
        view_id IN (
            SELECT id FROM explorer_views
            WHERE created_by = auth.uid()
        )
    );

-- RLS policies for explorer_view_filters
CREATE POLICY "Users can view filters for their org's views" ON explorer_view_filters
    FOR SELECT USING (
        view_id IN (
            SELECT id FROM explorer_views
            WHERE organization_id IN (
                SELECT organization_id FROM users WHERE id = auth.uid()
            )
        )
    );

CREATE POLICY "Users can manage filters for views they created" ON explorer_view_filters
    FOR ALL USING (
        view_id IN (
            SELECT id FROM explorer_views
            WHERE created_by = auth.uid()
        )
    );

-- RLS policies for explorer_view_sorts
CREATE POLICY "Users can view sorts for their org's views" ON explorer_view_sorts
    FOR SELECT USING (
        view_id IN (
            SELECT id FROM explorer_views
            WHERE organization_id IN (
                SELECT organization_id FROM users WHERE id = auth.uid()
            )
        )
    );

CREATE POLICY "Users can manage sorts for views they created" ON explorer_view_sorts
    FOR ALL USING (
        view_id IN (
            SELECT id FROM explorer_views
            WHERE created_by = auth.uid()
        )
    );

-- Add updated_at triggers for new tables
CREATE TRIGGER set_updated_at_explorer_view_columns
    BEFORE UPDATE ON explorer_view_columns
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER set_updated_at_explorer_view_filters
    BEFORE UPDATE ON explorer_view_filters
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER set_updated_at_explorer_view_sorts
    BEFORE UPDATE ON explorer_view_sorts
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();

-- Add comments for documentation
COMMENT ON TABLE explorer_view_columns IS 'Stores column configuration for each explorer view';
COMMENT ON TABLE explorer_view_filters IS 'Stores filter conditions for each explorer view';
COMMENT ON TABLE explorer_view_sorts IS 'Stores sort order configuration for each explorer view';

COMMENT ON COLUMN explorer_view_columns.column_key IS 'Unique identifier for the column within the view';
COMMENT ON COLUMN explorer_view_columns.position IS 'Display order of the column (0-based)';
COMMENT ON COLUMN explorer_view_columns.width IS 'Column width in pixels (optional)';
COMMENT ON COLUMN explorer_view_columns.visible IS 'Whether the column is visible in the view';

COMMENT ON COLUMN explorer_view_filters.facet_key IS 'The field/facet to filter on';
COMMENT ON COLUMN explorer_view_filters.op IS 'The filter operator to apply';
COMMENT ON COLUMN explorer_view_filters.value IS 'The filter value (stored as JSONB for flexibility)';
COMMENT ON COLUMN explorer_view_filters.position IS 'Display order of the filter';

COMMENT ON COLUMN explorer_view_sorts.column_key IS 'The column to sort by';
COMMENT ON COLUMN explorer_view_sorts.direction IS 'Sort direction (asc or desc)';
COMMENT ON COLUMN explorer_view_sorts.priority IS 'Sort priority (lower numbers = higher priority)';