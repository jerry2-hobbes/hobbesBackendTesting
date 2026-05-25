-- Add overview_position to video_segment_metadata
-- This field indicates if a segment is part of the product overview tour and its position
-- NULL = not in overview tour
-- 1, 2, 3, ... = position in the tour sequence

-- Add overview_position column if it doesn't exist
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'video_segment_metadata'
        AND column_name = 'overview_position'
    ) THEN
        ALTER TABLE video_segment_metadata ADD COLUMN overview_position INTEGER;
    END IF;
END $$;

-- Add index for overview_position to support filtering and ordering
-- This makes queries like "WHERE overview_position IS NOT NULL ORDER BY overview_position" efficient
CREATE INDEX IF NOT EXISTS ix_video_segment_metadata_overview_position
ON video_segment_metadata(overview_position)
WHERE overview_position IS NOT NULL;

COMMENT ON COLUMN video_segment_metadata.overview_position IS 'Position in product overview tour (NULL = not in tour, 1,2,3... = tour order)';
