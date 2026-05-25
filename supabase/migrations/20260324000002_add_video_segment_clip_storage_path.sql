ALTER TABLE video_segments
  ADD COLUMN IF NOT EXISTS clip_storage_path TEXT;
