-- Drop dom_blob_uri column from session_rows table
-- This column was storing an obsolete GCS path and is redundant with dom_recording_metadata.dom_recording_path

ALTER TABLE session_rows DROP COLUMN IF EXISTS dom_blob_uri;
