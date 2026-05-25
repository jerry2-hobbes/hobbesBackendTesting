-- Enable RLS for new analytics tables (no policies defined)

BEGIN;

ALTER TABLE public.session_rows ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.evidence ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.session_timeline_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.session_friction_points ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.session_intents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.session_stories ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.session_tags_core ENABLE ROW LEVEL SECURITY;

COMMIT;
