-- Add user insights columns to user_rows table
-- These columns store LLM-generated insights about each user

ALTER TABLE user_rows
ADD COLUMN IF NOT EXISTS summary TEXT,
ADD COLUMN IF NOT EXISTS opportunities TEXT,
ADD COLUMN IF NOT EXISTS struggles TEXT;

COMMENT ON COLUMN user_rows.summary IS 'LLM-generated summary of user behavior and patterns';
COMMENT ON COLUMN user_rows.opportunities IS 'LLM-identified opportunities for user engagement or product improvement';
COMMENT ON COLUMN user_rows.struggles IS 'LLM-identified user pain points and struggles';
