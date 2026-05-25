-- Create video_segment_metadata table
-- Stores user-defined metadata (tags, labels, descriptions) for video segments
-- Works with both auto-generated segments (from CloudGlue ingestion) and
-- custom manual segments created by users.

CREATE TABLE IF NOT EXISTS video_segment_metadata (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_video_id UUID NOT NULL REFERENCES organization_videos(id) ON DELETE CASCADE,
    cloudglue_segmentation_id TEXT NOT NULL,
    cloudglue_segment_id TEXT NOT NULL,
    segment_type TEXT NOT NULL DEFAULT 'auto',
    label TEXT,
    description TEXT,
    tags JSONB DEFAULT '[]'::jsonb,
    custom_metadata JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
);

-- Indexes for performance
CREATE INDEX IF NOT EXISTS ix_video_segment_metadata_video_id ON video_segment_metadata(organization_video_id);
CREATE INDEX IF NOT EXISTS ix_video_segment_metadata_segmentation_id ON video_segment_metadata(cloudglue_segmentation_id);

-- Ensure uniqueness: one metadata record per segment
CREATE UNIQUE INDEX IF NOT EXISTS ix_video_segment_metadata_unique_segment ON video_segment_metadata(cloudglue_segmentation_id, cloudglue_segment_id);

-- Add comment for documentation
COMMENT ON TABLE video_segment_metadata IS 'User-defined metadata overlay for CloudGlue video segments';
COMMENT ON COLUMN video_segment_metadata.segment_type IS 'auto for ingestion segments, custom for user-created';
