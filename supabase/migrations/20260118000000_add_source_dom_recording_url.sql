-- Add source DOM recording URL to organization_videos table
-- Stores the URL to the source rrweb JSON recording when a video is generated from a DOM recording
-- This enables slicing the DOM recording into segments for direct rrweb playback in the widget

ALTER TABLE organization_videos
ADD COLUMN source_dom_recording_url TEXT;

-- Add comment for documentation
COMMENT ON COLUMN organization_videos.source_dom_recording_url IS 'URL to the source rrweb JSON recording if this video was generated from a DOM recording';
