-- Add audio recording support to session_recordings table
-- Allows storing audio files from voice calls for replay and analysis

-- Add audio recording fields to session_recordings
ALTER TABLE session_recordings
ADD COLUMN audio_recording_url TEXT,
ADD COLUMN audio_duration_seconds INTEGER;

-- Add comments for documentation
COMMENT ON COLUMN session_recordings.audio_recording_url IS 'Supabase Storage URL for the audio recording of the call';
COMMENT ON COLUMN session_recordings.audio_duration_seconds IS 'Total call duration in seconds';
