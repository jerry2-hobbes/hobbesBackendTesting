-- Migration: Drop CloudGlue tables and columns
-- Date: 2026-01-06
-- Description: Remove CloudGlue integration tables and columns after full deprecation
--              All video segmentation now uses local video_segments table

-- ============================================================================
-- DROP TABLES
-- ============================================================================

-- Drop video_segment_metadata table (CloudGlue segment metadata overlay)
-- Data has been migrated to video_segments table
DROP TABLE IF EXISTS video_segment_metadata CASCADE;

-- Drop organization_cloudglue_collections table (CloudGlue collection mappings)
DROP TABLE IF EXISTS organization_cloudglue_collections CASCADE;

-- ============================================================================
-- DROP FUNCTIONS AND TRIGGERS
-- ============================================================================

-- Drop the trigger function for organization_cloudglue_collections
DROP FUNCTION IF EXISTS update_organization_cloudglue_collections_updated_at() CASCADE;

-- ============================================================================
-- DROP COLUMNS FROM organization_videos
-- ============================================================================

-- Remove CloudGlue-specific columns from organization_videos table
-- These were used for CloudGlue file/collection/job tracking
ALTER TABLE organization_videos
    DROP COLUMN IF EXISTS cloudglue_file_id,
    DROP COLUMN IF EXISTS cloudglue_collection_id,
    DROP COLUMN IF EXISTS cloudglue_segmentation_job_id;

-- ============================================================================
-- VERIFICATION COMMENTS
-- ============================================================================

COMMENT ON TABLE organization_videos IS 'Organization videos with local segmentation (CloudGlue deprecated)';
