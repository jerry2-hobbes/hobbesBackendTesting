-- Add AI-related fields to video_segment_metadata
-- ai_context: Notes/instructions for the AI about how to use this segment
-- content_type: Category of content (demo, tutorial, overview, troubleshooting, etc.)

-- Add ai_context column if it doesn't exist
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'video_segment_metadata'
        AND column_name = 'ai_context'
    ) THEN
        ALTER TABLE video_segment_metadata ADD COLUMN ai_context TEXT;
    END IF;
END $$;

-- Add content_type column if it doesn't exist
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'video_segment_metadata'
        AND column_name = 'content_type'
    ) THEN
        ALTER TABLE video_segment_metadata ADD COLUMN content_type TEXT;
    END IF;
END $$;

-- Add index for content_type to support filtering by type
CREATE INDEX IF NOT EXISTS ix_video_segment_metadata_content_type ON video_segment_metadata(content_type);

COMMENT ON COLUMN video_segment_metadata.ai_context IS 'Instructions or context for AI when referencing this segment';
COMMENT ON COLUMN video_segment_metadata.content_type IS 'Content category: demo, tutorial, overview, troubleshooting, etc.';
