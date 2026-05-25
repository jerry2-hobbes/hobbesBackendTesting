ALTER TABLE public.demo_recording_sessions
ADD COLUMN IF NOT EXISTS narration_start_ms integer;
