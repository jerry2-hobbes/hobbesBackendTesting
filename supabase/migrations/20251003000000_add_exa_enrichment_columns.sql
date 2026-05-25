-- Add Exa enrichment columns to user_rows table
ALTER TABLE user_rows
ADD COLUMN IF NOT EXISTS company TEXT,
ADD COLUMN IF NOT EXISTS company_description TEXT,
ADD COLUMN IF NOT EXISTS education TEXT,
ADD COLUMN IF NOT EXISTS profile_image_url TEXT;

-- Add indexes for faster searching
CREATE INDEX IF NOT EXISTS idx_user_rows_company ON user_rows(organization_id, company);

-- Add comment
COMMENT ON COLUMN user_rows.company IS 'Company name from Exa enrichment';
COMMENT ON COLUMN user_rows.company_description IS 'Company description from Exa enrichment';
COMMENT ON COLUMN user_rows.education IS 'Educational background from Exa enrichment';
COMMENT ON COLUMN user_rows.profile_image_url IS 'Profile image URL from Exa enrichment';
