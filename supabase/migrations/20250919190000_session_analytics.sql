-- Session analytics schema: new tables + alterations
-- Creates: session_rows, evidence, session_timeline_events, session_friction_points,
--          session_intents, session_stories, session_tags_core
-- Alters:   session_insights (add analytics fields)
--           session_recordings (link to session_rows)

BEGIN;

-- 1) Core session row table
CREATE TABLE IF NOT EXISTS public.session_rows (
  organization_id uuid NOT NULL,
  session_id uuid NOT NULL DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL,
  -- Time fields
  started_at timestamptz NOT NULL,
  ended_at timestamptz,
  duration_s integer NOT NULL,
  -- Device and browser info
  source varchar(50),
  device varchar(50),
  os varchar(100),
  browser varchar(100),
  -- Geo
  geo_country varchar(10),
  geo_region varchar(50),
  -- Release info
  release varchar(100),
  -- Outcome
  outcome varchar(20) NOT NULL,
  outcome_reason text,
  outcome_confidence varchar(10) NOT NULL,
  -- Intent
  primary_intent text,
  secondary_intents text[],
  -- Flow tracking
  step_max integer,
  time_to_first_value_s integer,
  -- Friction metrics
  friction_score double precision NOT NULL DEFAULT 0.0,
  rage_clicks integer NOT NULL DEFAULT 0,
  dead_clicks integer NOT NULL DEFAULT 0,
  backtracks integer NOT NULL DEFAULT 0,
  -- Activity metrics
  event_count integer NOT NULL DEFAULT 0,
  distinct_pages integer NOT NULL DEFAULT 0,
  avg_time_between_actions_ms integer,
  -- Processing
  story_tokens integer,
  generated_at timestamptz DEFAULT now(),
  -- URLs
  replay_url text,
  dom_blob_uri text,
  -- PK and constraints
  CONSTRAINT session_rows_pkey PRIMARY KEY (organization_id, session_id)
);

-- Required because other tables reference session_rows(session_id) alone
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE c.conname = 'session_rows_session_id_key'
      AND n.nspname = 'public'
      AND t.relname = 'session_rows'
  ) THEN
    ALTER TABLE public.session_rows
      ADD CONSTRAINT session_rows_session_id_key UNIQUE (session_id);
  END IF;
END$$;

ALTER TABLE public.session_rows
  ADD CONSTRAINT session_rows_org_fkey
    FOREIGN KEY (organization_id)
    REFERENCES public.organizations(id);


-- 2) Evidence
CREATE TABLE IF NOT EXISTS public.evidence (
  evidence_id uuid NOT NULL DEFAULT gen_random_uuid(),
  session_id uuid NOT NULL,
  timestamp_rel_s double precision NOT NULL,
  description text NOT NULL,
  type varchar(50) NOT NULL,
  confidence varchar(10) NOT NULL,
  element_selector text,
  CONSTRAINT evidence_pkey PRIMARY KEY (evidence_id)
);

ALTER TABLE public.evidence
  ADD CONSTRAINT evidence_session_fkey
    FOREIGN KEY (session_id)
    REFERENCES public.session_rows(session_id);


-- 3) Session timeline events
CREATE TABLE IF NOT EXISTS public.session_timeline_events (
  event_id uuid NOT NULL DEFAULT gen_random_uuid(),
  session_id uuid NOT NULL,
  timestamp_rel_s double precision NOT NULL,
  step_label varchar(200),
  action text NOT NULL,
  notable_ui text[],
  evidence_id uuid,
  sequence_order integer NOT NULL,
  CONSTRAINT session_timeline_events_pkey PRIMARY KEY (event_id)
);

ALTER TABLE public.session_timeline_events
  ADD CONSTRAINT timeline_session_fkey
    FOREIGN KEY (session_id)
    REFERENCES public.session_rows(session_id);


-- 4) Session friction points
CREATE TABLE IF NOT EXISTS public.session_friction_points (
  friction_id uuid NOT NULL DEFAULT gen_random_uuid(),
  session_id uuid NOT NULL,
  type varchar(50) NOT NULL,
  severity integer NOT NULL,
  description text NOT NULL,
  evidence_ids uuid[] NOT NULL,
  recommendation text,
  impact_score double precision,
  CONSTRAINT session_friction_points_pkey PRIMARY KEY (friction_id)
);

ALTER TABLE public.session_friction_points
  ADD CONSTRAINT friction_session_fkey
    FOREIGN KEY (session_id)
    REFERENCES public.session_rows(session_id);


-- 5) Session intents
CREATE TABLE IF NOT EXISTS public.session_intents (
  intent_id uuid NOT NULL DEFAULT gen_random_uuid(),
  session_id uuid NOT NULL,
  intent varchar(200) NOT NULL,
  is_primary boolean NOT NULL DEFAULT false,
  confidence varchar(10),
  evidence_ids uuid[],
  detected_at_timestamp_s double precision,
  CONSTRAINT session_intents_pkey PRIMARY KEY (intent_id)
);

ALTER TABLE public.session_intents
  ADD CONSTRAINT session_intents_session_fkey
    FOREIGN KEY (session_id)
    REFERENCES public.session_rows(session_id);


-- 6) Session story (1:1 with session)
CREATE TABLE IF NOT EXISTS public.session_stories (
  session_id uuid NOT NULL,
  core_objective jsonb NOT NULL,
  summary_markdown text NOT NULL,
  summary_plaintext text NOT NULL,
  outcome jsonb NOT NULL,
  play_by_play jsonb NOT NULL,
  friction_items jsonb NOT NULL,
  confidence_overall varchar(10) NOT NULL,
  confidence_notes text,
  CONSTRAINT session_stories_pkey PRIMARY KEY (session_id)
);

ALTER TABLE public.session_stories
  ADD CONSTRAINT session_story_session_fkey
    FOREIGN KEY (session_id)
    REFERENCES public.session_rows(session_id);


-- 7) Session tags (composite key)
CREATE TABLE IF NOT EXISTS public.session_tags_core (
  organization_id uuid NOT NULL,
  session_id uuid NOT NULL,
  flow varchar(200),
  step_label varchar(200),
  device varchar(50),
  browser varchar(100),
  release varchar(100),
  plan varchar(100),
  intents text[],
  friction text[],
  surface text[],
  day varchar(10),
  week_start varchar(10),
  month varchar(7),
  quarter varchar(7),
  CONSTRAINT session_tags_core_pkey PRIMARY KEY (organization_id, session_id)
);

ALTER TABLE public.session_tags_core
  ADD CONSTRAINT session_tags_org_fkey
    FOREIGN KEY (organization_id)
    REFERENCES public.organizations(id);

ALTER TABLE public.session_tags_core
  ADD CONSTRAINT session_tags_session_fkey
    FOREIGN KEY (session_id)
    REFERENCES public.session_rows(session_id);


-- 8) Alter existing: session_insights – add analytics fields
ALTER TABLE public.session_insights
  ADD COLUMN IF NOT EXISTS objective                text,
  ADD COLUMN IF NOT EXISTS objective_confidence     varchar(20),
  ADD COLUMN IF NOT EXISTS outcome                  varchar(50),
  ADD COLUMN IF NOT EXISTS outcome_confidence       varchar(20),
  ADD COLUMN IF NOT EXISTS outcome_evidence         jsonb,
  ADD COLUMN IF NOT EXISTS friction_items           jsonb,
  ADD COLUMN IF NOT EXISTS key_moments              jsonb,
  ADD COLUMN IF NOT EXISTS user_behavior_insights   text,
  ADD COLUMN IF NOT EXISTS story_markdown           text,
  ADD COLUMN IF NOT EXISTS story_plaintext          text,
  ADD COLUMN IF NOT EXISTS metrics                  jsonb,
  ADD COLUMN IF NOT EXISTS token_usage              jsonb,
  ADD COLUMN IF NOT EXISTS analysis_timestamp       timestamptz;


-- 9) Alter existing: session_recordings – link to session_rows
ALTER TABLE public.session_recordings
  ADD COLUMN IF NOT EXISTS session_row_id uuid;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'session_recordings_session_row_id_fkey'
  ) THEN
    ALTER TABLE public.session_recordings
      ADD CONSTRAINT session_recordings_session_row_id_fkey
      FOREIGN KEY (session_row_id)
      REFERENCES public.session_rows(session_id)
      ON DELETE SET NULL;
  END IF;
END$$;

CREATE INDEX IF NOT EXISTS idx_session_recordings_session_row_id
  ON public.session_recordings (session_row_id);


-- 10) Permissions to align with existing policy approach
GRANT ALL ON TABLE public.session_rows TO anon, authenticated, service_role;
GRANT ALL ON TABLE public.evidence TO anon, authenticated, service_role;
GRANT ALL ON TABLE public.session_timeline_events TO anon, authenticated, service_role;
GRANT ALL ON TABLE public.session_friction_points TO anon, authenticated, service_role;
GRANT ALL ON TABLE public.session_intents TO anon, authenticated, service_role;
GRANT ALL ON TABLE public.session_stories TO anon, authenticated, service_role;
GRANT ALL ON TABLE public.session_tags_core TO anon, authenticated, service_role;

COMMIT;
