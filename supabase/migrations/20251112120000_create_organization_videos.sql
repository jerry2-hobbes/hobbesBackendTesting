-- Create organization_videos table for tracking uploaded videos and CloudGlue mappings
CREATE TABLE IF NOT EXISTS organization_videos (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,

    -- Original file information
    original_filename TEXT NOT NULL,
    title TEXT,
    description TEXT,

    -- Supabase storage
    supabase_storage_path TEXT NOT NULL,
    supabase_bucket_name TEXT NOT NULL DEFAULT 'videos',

    -- CloudGlue integration
    cloudglue_file_id TEXT,
    cloudglue_collection_id TEXT,
    cloudglue_segmentation_job_id TEXT,

    -- Processing status
    status TEXT NOT NULL DEFAULT 'pending',
    -- Status values: pending, uploading, segmenting, adding_to_collection, ready, failed
    error_message TEXT,

    -- Video metadata
    duration_seconds FLOAT,
    file_size_bytes BIGINT,
    mime_type TEXT,
    video_metadata JSONB,

    -- Timestamps
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),

    -- Indexes
    CONSTRAINT organization_videos_status_check CHECK (status IN ('pending', 'uploading', 'segmenting', 'adding_to_collection', 'ready', 'failed'))
);

-- Create indexes
CREATE INDEX idx_organization_videos_org_id ON organization_videos(organization_id);
CREATE INDEX idx_organization_videos_status ON organization_videos(status);
CREATE INDEX idx_organization_videos_cloudglue_file_id ON organization_videos(cloudglue_file_id);
CREATE INDEX idx_organization_videos_cloudglue_collection_id ON organization_videos(cloudglue_collection_id);

-- Create updated_at trigger
CREATE OR REPLACE FUNCTION update_organization_videos_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER organization_videos_updated_at
    BEFORE UPDATE ON organization_videos
    FOR EACH ROW
    EXECUTE FUNCTION update_organization_videos_updated_at();

-- Add comment
COMMENT ON TABLE organization_videos IS 'Tracks organization videos stored in Supabase and their CloudGlue segmentation mappings';
