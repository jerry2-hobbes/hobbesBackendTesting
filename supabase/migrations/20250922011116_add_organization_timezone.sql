-- Add timezone column to organizations table
ALTER TABLE public.organizations
ADD COLUMN IF NOT EXISTS timezone text DEFAULT 'UTC';

-- Add index for timezone queries
CREATE INDEX IF NOT EXISTS idx_organizations_timezone
ON public.organizations(timezone);