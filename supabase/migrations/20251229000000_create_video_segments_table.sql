-- Migration: Create video_segments table for self-hosted video segmentation
-- This replaces CloudGlue dependency with local storage
--
-- Changes:
-- 1. Creates video_segments table (replaces CloudGlue segment storage)
-- 2. Creates video_segmentations table (groups of segments)
-- 3. Adds indexes for efficient search and retrieval
-- 4. Sets up full-text search for segment content

-- ============================================================================
-- TABLE: video_segmentations
-- Groups segments together (replaces CloudGlue segmentation jobs)
-- ============================================================================
CREATE TABLE IF NOT EXISTS video_segmentations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Foreign key to video
    organization_video_id UUID NOT NULL REFERENCES organization_videos(id) ON DELETE CASCADE,

    -- Segmentation metadata
    name TEXT,  -- Optional user-friendly name
    segmentation_type TEXT NOT NULL DEFAULT 'manual',  -- 'manual' or 'auto'

    -- Status tracking
    status TEXT NOT NULL DEFAULT 'pending',  -- pending, processing, completed, failed
    error_message TEXT,

    -- Timestamps
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Index for fast video lookups
CREATE INDEX IF NOT EXISTS ix_video_segmentations_video_id
    ON video_segmentations(organization_video_id);

-- Index for status filtering
CREATE INDEX IF NOT EXISTS ix_video_segmentations_status
    ON video_segmentations(status);

-- ============================================================================
-- TABLE: video_segments
-- Individual segment data (replaces CloudGlue segments + video_segment_metadata)
-- ============================================================================
CREATE TABLE IF NOT EXISTS video_segments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Foreign keys
    organization_video_id UUID NOT NULL REFERENCES organization_videos(id) ON DELETE CASCADE,
    video_segmentation_id UUID REFERENCES video_segmentations(id) ON DELETE CASCADE,

    -- Segment timing (core data previously in CloudGlue)
    start_time_seconds FLOAT NOT NULL,
    end_time_seconds FLOAT NOT NULL,
    -- Note: duration computed in app layer as (end_time_seconds - start_time_seconds)
    segment_order INTEGER NOT NULL DEFAULT 0,

    -- Thumbnail (self-hosted in Supabase Storage)
    thumbnail_storage_path TEXT,  -- Path in Supabase storage bucket
    thumbnail_url TEXT,  -- Signed URL (can be regenerated)

    -- Content analysis (from Gemini or manual input)
    visual_description TEXT,  -- What's shown in this segment
    speech_transcript TEXT,   -- What's said in this segment
    scene_text TEXT,          -- Any on-screen text detected

    -- User-defined metadata (previously in video_segment_metadata)
    label TEXT,               -- User-friendly name for the segment
    description TEXT,         -- Detailed description
    tags JSONB DEFAULT '[]'::jsonb,  -- Array of tag strings
    custom_metadata JSONB DEFAULT '{}'::jsonb,  -- Flexible additional data

    -- AI-related fields
    ai_context TEXT,          -- Instructions/context for AI when referencing this segment
    content_type TEXT,        -- Content category: demo, tutorial, overview, troubleshooting, etc.

    -- Overview tour configuration
    overview_position INTEGER,  -- Position in product overview tour (NULL = not in overview)

    -- Segment type tracking
    segment_type TEXT NOT NULL DEFAULT 'manual',  -- 'manual' or 'auto'

    -- Timestamps
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============================================================================
-- INDEXES for video_segments
-- ============================================================================

-- Fast lookups by video
CREATE INDEX IF NOT EXISTS ix_video_segments_video_id
    ON video_segments(organization_video_id);

-- Fast lookups by segmentation
CREATE INDEX IF NOT EXISTS ix_video_segments_segmentation_id
    ON video_segments(video_segmentation_id);

-- Ordering within a segmentation
CREATE INDEX IF NOT EXISTS ix_video_segments_order
    ON video_segments(video_segmentation_id, segment_order);

-- Content type filtering
CREATE INDEX IF NOT EXISTS ix_video_segments_content_type
    ON video_segments(content_type) WHERE content_type IS NOT NULL;

-- Overview tour ordering
CREATE INDEX IF NOT EXISTS ix_video_segments_overview
    ON video_segments(organization_video_id, overview_position)
    WHERE overview_position IS NOT NULL;

-- Full-text search across all searchable text content
-- Note: tags are JSONB and searched separately via @> operator
CREATE INDEX IF NOT EXISTS ix_video_segments_search
    ON video_segments
    USING GIN (to_tsvector('english',
        COALESCE(label, '') || ' ' ||
        COALESCE(description, '') || ' ' ||
        COALESCE(visual_description, '') || ' ' ||
        COALESCE(speech_transcript, '') || ' ' ||
        COALESCE(scene_text, '')
    ));

-- GIN index for tags JSONB array search
CREATE INDEX IF NOT EXISTS ix_video_segments_tags
    ON video_segments USING GIN (tags);

-- ============================================================================
-- TRIGGER: Auto-update updated_at timestamp
-- ============================================================================
CREATE OR REPLACE FUNCTION update_video_segments_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trigger_video_segments_updated_at
    BEFORE UPDATE ON video_segments
    FOR EACH ROW
    EXECUTE FUNCTION update_video_segments_updated_at();

CREATE TRIGGER trigger_video_segmentations_updated_at
    BEFORE UPDATE ON video_segmentations
    FOR EACH ROW
    EXECUTE FUNCTION update_video_segments_updated_at();

-- ============================================================================
-- COMMENTS for documentation
-- ============================================================================
COMMENT ON TABLE video_segmentations IS 'Groups of video segments (replaces CloudGlue segmentation jobs)';
COMMENT ON TABLE video_segments IS 'Individual video segments with timing, thumbnails, and metadata (replaces CloudGlue + video_segment_metadata)';

COMMENT ON COLUMN video_segments.start_time_seconds IS 'Segment start time in seconds from video beginning';
COMMENT ON COLUMN video_segments.end_time_seconds IS 'Segment end time in seconds from video beginning';
-- Note: duration_seconds is computed in application layer (end - start)
COMMENT ON COLUMN video_segments.thumbnail_storage_path IS 'Path to thumbnail in Supabase storage (e.g., thumbnails/{org_id}/{video_id}/{segment_id}.jpg)';
COMMENT ON COLUMN video_segments.visual_description IS 'AI-generated description of visual content in segment';
COMMENT ON COLUMN video_segments.speech_transcript IS 'Transcription of speech in segment';
COMMENT ON COLUMN video_segments.overview_position IS 'Position in product overview tour (1, 2, 3...) or NULL if not in tour';
