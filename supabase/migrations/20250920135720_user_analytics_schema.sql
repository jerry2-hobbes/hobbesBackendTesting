-- User Analytics schema (tables + types)
-- Creates: user_rows, user_tags_core, user_rollups, user_recent_sessions, user_next_best_actions
-- Also creates enum types: confidence, outcome_label, rollup_window

-- Ensure required extensions (for gen_random_uuid in other tables, timestamps, etc.)
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- Create enum types if not exist
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'confidence') THEN
        CREATE TYPE confidence AS ENUM ('low', 'medium', 'high');
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'outcome_label') THEN
        CREATE TYPE outcome_label AS ENUM ('success', 'abandon', 'error', 'unknown');
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'rollup_window') THEN
        CREATE TYPE rollup_window AS ENUM ('7d', '30d', '90d');
    END IF;
END$$;

-- Main user fact table
CREATE TABLE IF NOT EXISTS public.user_rows (
    organization_id uuid NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    external_id text NULL,
    email text NULL,
    full_name text NULL,
    username text NULL,
    phone text NULL,
    first_seen_at timestamptz NULL,
    last_seen_at timestamptz NULL,
    signup_date date NULL,
    plan text NULL,
    role text NULL,
    device_primary text NULL,
    browser_primary text NULL,
    country text NULL,
    region text NULL,
    timezone text NULL DEFAULT 'UTC',
    is_active boolean DEFAULT false,
    sessions_30d integer DEFAULT 0,
    active_days_30d integer DEFAULT 0,
    avg_session_duration_30d integer NULL,
    adoption_score_30d double precision NULL,
    friction_score_30d double precision NULL,
    churn_risk_score double precision NULL,
    taxonomy_version text NOT NULL DEFAULT '2025-09',
    generated_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT user_rows_pkey PRIMARY KEY (organization_id, user_id),
    CONSTRAINT check_adoption_score_range CHECK (adoption_score_30d >= 0 AND adoption_score_30d <= 100),
    CONSTRAINT check_friction_score_range CHECK (friction_score_30d >= 0 AND friction_score_30d <= 1),
    CONSTRAINT check_churn_risk_range CHECK (churn_risk_score >= 0 AND churn_risk_score <= 1)
);

-- Fast filter tags and cohort facets
CREATE TABLE IF NOT EXISTS public.user_tags_core (
    organization_id uuid NOT NULL,
    user_id uuid NOT NULL,
    plan text NULL,
    role text NULL,
    device_primary text NULL,
    browser_primary text NULL,
    country text NULL,
    region text NULL,
    top_intents text[] NULL,
    top_frictions text[] NULL,
    top_surfaces text[] NULL,
    signup_day date NULL,
    signup_month text NULL,
    last_seen_day date NULL,
    last_seen_month text NULL,
    taxonomy_version text NOT NULL DEFAULT '2025-09',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT user_tags_core_pkey PRIMARY KEY (organization_id, user_id),
    CONSTRAINT fk_user_tags_core_user_rows FOREIGN KEY (organization_id, user_id)
        REFERENCES public.user_rows(organization_id, user_id) ON DELETE CASCADE
);

-- Windowed aggregates per user
CREATE TABLE IF NOT EXISTS public.user_rollups (
    organization_id uuid NOT NULL,
    user_id uuid NOT NULL,
    time_window rollup_window NOT NULL,
    sessions integer NOT NULL DEFAULT 0,
    active_days integer NOT NULL DEFAULT 0,
    avg_session_duration_s integer NULL,
    success_rate double precision NULL,
    abandon_rate double precision NULL,
    scores_adoption double precision NULL,
    scores_friction double precision NULL,
    scores_churn_risk double precision NULL,
    refreshed_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT user_rollups_pkey PRIMARY KEY (organization_id, user_id, time_window),
    CONSTRAINT fk_user_rollups_user_rows FOREIGN KEY (organization_id, user_id)
        REFERENCES public.user_rows(organization_id, user_id) ON DELETE CASCADE,
    CONSTRAINT check_success_rate_range CHECK (success_rate >= 0 AND success_rate <= 1),
    CONSTRAINT check_abandon_rate_range CHECK (abandon_rate >= 0 AND abandon_rate <= 1),
    CONSTRAINT check_rollup_adoption_range CHECK (scores_adoption >= 0 AND scores_adoption <= 100),
    CONSTRAINT check_rollup_friction_range CHECK (scores_friction >= 0 AND scores_friction <= 1),
    CONSTRAINT check_rollup_churn_range CHECK (scores_churn_risk >= 0 AND scores_churn_risk <= 1)
);

-- Last N recent sessions per user
CREATE TABLE IF NOT EXISTS public.user_recent_sessions (
    organization_id uuid NOT NULL,
    user_id uuid NOT NULL,
    session_id uuid NOT NULL,
    started_at timestamptz NOT NULL,
    duration_s integer NOT NULL,
    flow text NULL,
    outcome outcome_label NOT NULL DEFAULT 'unknown',
    rank_order integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT user_recent_sessions_pkey PRIMARY KEY (organization_id, user_id, session_id),
    CONSTRAINT fk_user_recent_sessions_user_rows FOREIGN KEY (organization_id, user_id)
        REFERENCES public.user_rows(organization_id, user_id) ON DELETE CASCADE,
    CONSTRAINT unique_user_session_rank UNIQUE (organization_id, user_id, rank_order)
);

-- Next best actions (top-3) per user
CREATE TABLE IF NOT EXISTS public.user_next_best_actions (
    organization_id uuid NOT NULL,
    user_id uuid NOT NULL,
    rank integer NOT NULL,
    action_key text NOT NULL,
    label text NOT NULL,
    reason text NULL,
    confidence confidence NULL,
    policy text NULL DEFAULT 'nba_v1_rules',
    refreshed_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT user_next_best_actions_pkey PRIMARY KEY (organization_id, user_id, rank),
    CONSTRAINT fk_user_next_best_actions_user_rows FOREIGN KEY (organization_id, user_id)
        REFERENCES public.user_rows(organization_id, user_id) ON DELETE CASCADE,
    CONSTRAINT check_nba_rank_range CHECK (rank >= 1 AND rank <= 3),
    CONSTRAINT unique_user_nba_rank UNIQUE (organization_id, user_id, rank)
);

-- Indexes for query performance (match ORM names)
CREATE INDEX IF NOT EXISTS idx_user_rows_email ON public.user_rows (organization_id, email);
CREATE INDEX IF NOT EXISTS idx_user_rows_external_id ON public.user_rows (organization_id, external_id);
CREATE INDEX IF NOT EXISTS idx_user_rows_last_seen ON public.user_rows (organization_id, last_seen_at);
CREATE INDEX IF NOT EXISTS idx_user_rows_active ON public.user_rows (organization_id, is_active);
CREATE INDEX IF NOT EXISTS idx_user_rows_plan ON public.user_rows (organization_id, plan);

CREATE INDEX IF NOT EXISTS idx_user_rollups_window ON public.user_rollups (organization_id, time_window);
CREATE INDEX IF NOT EXISTS idx_user_rollups_refreshed ON public.user_rollups (refreshed_at);

CREATE INDEX IF NOT EXISTS idx_user_recent_sessions_started ON public.user_recent_sessions (organization_id, user_id, started_at);
CREATE INDEX IF NOT EXISTS idx_user_recent_sessions_rank ON public.user_recent_sessions (organization_id, user_id, rank_order);

CREATE INDEX IF NOT EXISTS idx_user_nba_refreshed ON public.user_next_best_actions (refreshed_at);

-- Indexes for user_tags_core (match ORM names)
CREATE INDEX IF NOT EXISTS idx_user_tags_plan ON public.user_tags_core (organization_id, plan);
CREATE INDEX IF NOT EXISTS idx_user_tags_role ON public.user_tags_core (organization_id, role);
CREATE INDEX IF NOT EXISTS idx_user_tags_device ON public.user_tags_core (organization_id, device_primary);
CREATE INDEX IF NOT EXISTS idx_user_tags_country ON public.user_tags_core (organization_id, country);
