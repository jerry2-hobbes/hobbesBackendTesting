-- Add DOM recording/audio storage paths for organization_videos
-- Prefer storing storage paths over signed URLs for durability

ALTER TABLE organization_videos
ADD COLUMN source_dom_recording_path TEXT,
ADD COLUMN source_dom_audio_path TEXT;

COMMENT ON COLUMN organization_videos.source_dom_recording_path IS 'Storage path to the source rrweb JSON recording';
COMMENT ON COLUMN organization_videos.source_dom_audio_path IS 'Storage path to the raw audio recording for the DOM session';
