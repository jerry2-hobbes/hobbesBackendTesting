-- Add terminology_bank JSONB column to sales_agents
-- Stores per-region terminology entries for localization.
-- Structure: {"AU": [{"term": "organisation", "context": "Use -isation spelling"}], ...}

ALTER TABLE public.sales_agents
ADD COLUMN IF NOT EXISTS terminology_bank JSONB;

COMMENT ON COLUMN public.sales_agents.terminology_bank IS
'Region-keyed terminology bank for localization. Keys are ISO country codes, values are arrays of {term, context} objects.';
