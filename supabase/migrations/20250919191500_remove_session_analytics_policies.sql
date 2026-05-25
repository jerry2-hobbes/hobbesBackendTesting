-- Remove any previously created RLS policies on new analytics tables
-- (RLS remains enabled; this just drops policies.)

BEGIN;

DROP POLICY IF EXISTS "Users can view session rows in their organizations" ON public.session_rows;
DROP POLICY IF EXISTS "Users can view evidence for their org sessions" ON public.evidence;
DROP POLICY IF EXISTS "Users can view timeline events for their org sessions" ON public.session_timeline_events;
DROP POLICY IF EXISTS "Users can view friction points for their org sessions" ON public.session_friction_points;
DROP POLICY IF EXISTS "Users can view intents for their org sessions" ON public.session_intents;
DROP POLICY IF EXISTS "Users can view session stories in their organizations" ON public.session_stories;
DROP POLICY IF EXISTS "Users can view session tags in their organizations" ON public.session_tags_core;

COMMIT;

