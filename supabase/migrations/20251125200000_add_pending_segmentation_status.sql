-- Add 'pending_segmentation' status for manual segmentation workflow
-- This status indicates a video is uploaded to Supabase but awaiting
-- user-defined segments before being added to CloudGlue collection

ALTER TABLE organization_videos
DROP CONSTRAINT organization_videos_status_check;

ALTER TABLE organization_videos
ADD CONSTRAINT organization_videos_status_check
CHECK (status IN ('pending', 'uploading', 'segmenting', 'adding_to_collection', 'ready', 'failed', 'pending_segmentation'));
