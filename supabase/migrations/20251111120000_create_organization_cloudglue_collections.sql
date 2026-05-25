-- Migration: Create organization_cloudglue_collections table
-- Date: 2025-11-11
-- Description: Map organizations to their CloudGlue video collections for agent tool calls

CREATE TABLE IF NOT EXISTS organization_cloudglue_collections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    cloudglue_collection_id TEXT NOT NULL,
    collection_name TEXT NOT NULL,
    collection_type TEXT NOT NULL DEFAULT 'media-descriptions',
    description TEXT,
    collection_metadata JSONB,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),

    -- Constraints
    CONSTRAINT org_cloudglue_collection_name_unique UNIQUE (organization_id, collection_name),
    CONSTRAINT cloudglue_collection_id_unique UNIQUE (cloudglue_collection_id),
    CONSTRAINT collection_name_not_empty CHECK (char_length(collection_name) > 0),
    CONSTRAINT cloudglue_collection_id_not_empty CHECK (char_length(cloudglue_collection_id) > 0)
);

-- Create indexes for performance
CREATE INDEX IF NOT EXISTS idx_org_cloudglue_organization_id ON organization_cloudglue_collections(organization_id);
CREATE INDEX IF NOT EXISTS idx_org_cloudglue_collection_id ON organization_cloudglue_collections(cloudglue_collection_id);
CREATE INDEX IF NOT EXISTS idx_org_cloudglue_updated_at ON organization_cloudglue_collections(updated_at DESC);

-- Add trigger to automatically update updated_at
CREATE OR REPLACE FUNCTION update_organization_cloudglue_collections_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS organization_cloudglue_collections_updated_at_trigger ON organization_cloudglue_collections;

CREATE TRIGGER organization_cloudglue_collections_updated_at_trigger
    BEFORE UPDATE ON organization_cloudglue_collections
    FOR EACH ROW
    EXECUTE FUNCTION update_organization_cloudglue_collections_updated_at();

-- Comments
COMMENT ON TABLE organization_cloudglue_collections IS 'Maps organizations to their CloudGlue video collections for agent video search';
COMMENT ON COLUMN organization_cloudglue_collections.organization_id IS 'Organization that owns this collection';
COMMENT ON COLUMN organization_cloudglue_collections.cloudglue_collection_id IS 'CloudGlue collection ID (from CloudGlue API)';
COMMENT ON COLUMN organization_cloudglue_collections.collection_name IS 'Human-readable name for the collection (e.g., "product-demos")';
COMMENT ON COLUMN organization_cloudglue_collections.collection_type IS 'CloudGlue collection type (media-descriptions, entities, etc.)';
COMMENT ON COLUMN organization_cloudglue_collections.description IS 'Purpose of this collection';
COMMENT ON COLUMN organization_cloudglue_collections.collection_metadata IS 'Additional metadata (video count, config, etc.)';
