-- Canonical interviewer knowledge state and ingestion batches.
-- This lets multiple interview sessions merge back into one resolved profile.

CREATE TABLE IF NOT EXISTS onboarding_interviewer_ingestion_batches (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  interviewer_id UUID NOT NULL REFERENCES onboarding_interviewers(id) ON DELETE CASCADE,
  organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
  created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  trigger_type TEXT NOT NULL DEFAULT 'upload',
  status TEXT NOT NULL DEFAULT 'pending',
  knowledge_asset_ids UUID[] NOT NULL DEFAULT '{}',
  base_profile_version INTEGER NOT NULL DEFAULT 0,
  merged_profile_version INTEGER,
  draft_synthesis JSONB,
  draft_open_questions JSONB NOT NULL DEFAULT '[]'::jsonb,
  draft_conflicts JSONB NOT NULL DEFAULT '[]'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS interviewer_id UUID REFERENCES onboarding_interviewers(id) ON DELETE CASCADE;
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS organization_id UUID REFERENCES organizations(id) ON DELETE CASCADE;
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL;
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS trigger_type TEXT NOT NULL DEFAULT 'upload';
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS knowledge_asset_ids UUID[] NOT NULL DEFAULT '{}';
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS base_profile_version INTEGER NOT NULL DEFAULT 0;
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS merged_profile_version INTEGER;
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS draft_synthesis JSONB;
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS draft_open_questions JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS draft_conflicts JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

CREATE INDEX IF NOT EXISTS idx_onboarding_ingestion_batches_interviewer
  ON onboarding_interviewer_ingestion_batches(interviewer_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_onboarding_ingestion_batches_org
  ON onboarding_interviewer_ingestion_batches(organization_id, created_at DESC);

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_trigger
    WHERE tgname = 'onboarding_ingestion_batches_updated_at'
  ) THEN
    CREATE TRIGGER onboarding_ingestion_batches_updated_at
      BEFORE UPDATE ON onboarding_interviewer_ingestion_batches
      FOR EACH ROW
      EXECUTE FUNCTION update_updated_at_column();
  END IF;
END $$;


CREATE TABLE IF NOT EXISTS onboarding_interviewer_knowledge_profiles (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  interviewer_id UUID NOT NULL UNIQUE REFERENCES onboarding_interviewers(id) ON DELETE CASCADE,
  organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
  version INTEGER NOT NULL DEFAULT 1,
  knowledge_profile JSONB NOT NULL DEFAULT '{}'::jsonb,
  confidence_by_area JSONB NOT NULL DEFAULT '{}'::jsonb,
  open_questions JSONB NOT NULL DEFAULT '[]'::jsonb,
  source_map JSONB NOT NULL DEFAULT '{}'::jsonb,
  last_ingestion_batch_id UUID REFERENCES onboarding_interviewer_ingestion_batches(id) ON DELETE SET NULL,
  last_merged_session_id UUID REFERENCES onboarding_interviewer_sessions(id) ON DELETE SET NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE onboarding_interviewer_knowledge_profiles
  ADD COLUMN IF NOT EXISTS interviewer_id UUID REFERENCES onboarding_interviewers(id) ON DELETE CASCADE;
ALTER TABLE onboarding_interviewer_knowledge_profiles
  ADD COLUMN IF NOT EXISTS organization_id UUID REFERENCES organizations(id) ON DELETE CASCADE;
ALTER TABLE onboarding_interviewer_knowledge_profiles
  ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE onboarding_interviewer_knowledge_profiles
  ADD COLUMN IF NOT EXISTS knowledge_profile JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE onboarding_interviewer_knowledge_profiles
  ADD COLUMN IF NOT EXISTS confidence_by_area JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE onboarding_interviewer_knowledge_profiles
  ADD COLUMN IF NOT EXISTS open_questions JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE onboarding_interviewer_knowledge_profiles
  ADD COLUMN IF NOT EXISTS source_map JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE onboarding_interviewer_knowledge_profiles
  ADD COLUMN IF NOT EXISTS last_ingestion_batch_id UUID REFERENCES onboarding_interviewer_ingestion_batches(id) ON DELETE SET NULL;
ALTER TABLE onboarding_interviewer_knowledge_profiles
  ADD COLUMN IF NOT EXISTS last_merged_session_id UUID REFERENCES onboarding_interviewer_sessions(id) ON DELETE SET NULL;
ALTER TABLE onboarding_interviewer_knowledge_profiles
  ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE onboarding_interviewer_knowledge_profiles
  ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'onboarding_interviewer_knowledge_profiles_interviewer_id_key'
  ) THEN
    ALTER TABLE onboarding_interviewer_knowledge_profiles
      ADD CONSTRAINT onboarding_interviewer_knowledge_profiles_interviewer_id_key
      UNIQUE (interviewer_id);
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_onboarding_knowledge_profiles_org
  ON onboarding_interviewer_knowledge_profiles(organization_id);

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_trigger
    WHERE tgname = 'onboarding_knowledge_profiles_updated_at'
  ) THEN
    CREATE TRIGGER onboarding_knowledge_profiles_updated_at
      BEFORE UPDATE ON onboarding_interviewer_knowledge_profiles
      FOR EACH ROW
      EXECUTE FUNCTION update_updated_at_column();
  END IF;
END $$;


ALTER TABLE onboarding_interviewer_sessions
  ADD COLUMN IF NOT EXISTS ingestion_batch_id UUID REFERENCES onboarding_interviewer_ingestion_batches(id) ON DELETE SET NULL;

ALTER TABLE onboarding_interviewer_sessions
  ADD COLUMN IF NOT EXISTS proposed_profile_patch JSONB;

ALTER TABLE onboarding_interviewer_sessions
  ADD COLUMN IF NOT EXISTS merge_status TEXT;

CREATE INDEX IF NOT EXISTS idx_onboarding_sessions_ingestion_batch
  ON onboarding_interviewer_sessions(ingestion_batch_id);
