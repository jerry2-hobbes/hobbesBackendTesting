-- Add video selection and config generation columns to onboarding_interviewers
ALTER TABLE onboarding_interviewers
  ADD COLUMN IF NOT EXISTS selected_video_ids JSONB DEFAULT '[]',
  ADD COLUMN IF NOT EXISTS video_overview JSONB,
  ADD COLUMN IF NOT EXISTS config_generation_status TEXT DEFAULT NULL;
-- config_generation_status: NULL | generating | completed | failed

-- Add 'content_video' to the asset_type CHECK constraint on onboarding_interviewer_assets.
-- The existing constraint (from migration 20260213) only allows: 'sales_deck', 'video', 'url', 'pdf'.
ALTER TABLE onboarding_interviewer_assets
  DROP CONSTRAINT IF EXISTS onboarding_interviewer_assets_asset_type_check;
ALTER TABLE onboarding_interviewer_assets
  ADD CONSTRAINT onboarding_interviewer_assets_asset_type_check
  CHECK (asset_type IN ('sales_deck', 'video', 'url', 'pdf', 'content_video'));
