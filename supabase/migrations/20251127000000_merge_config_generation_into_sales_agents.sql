-- Migration: Merge config_generation_jobs into sales_agents table
-- This simplifies the codebase by tracking generation state directly on the sales_agent

-- Add generation tracking columns to sales_agents
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS generation_status VARCHAR(20);
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS generation_started_at TIMESTAMPTZ;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS generation_completed_at TIMESTAMPTZ;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS generation_error_message TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS generation_input_url TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS generation_token_usage JSONB;

-- Add comment for documentation
COMMENT ON COLUMN sales_agents.generation_status IS 'Status of config generation: pending, generating, applying, completed, failed';
COMMENT ON COLUMN sales_agents.generation_started_at IS 'When the config generation job started';
COMMENT ON COLUMN sales_agents.generation_completed_at IS 'When the config generation job completed (success or failure)';
COMMENT ON COLUMN sales_agents.generation_error_message IS 'Error message if generation failed';
COMMENT ON COLUMN sales_agents.generation_input_url IS 'Company website URL used for generation';
COMMENT ON COLUMN sales_agents.generation_token_usage IS 'Token usage metadata from Gemini API';

-- Drop the old config_generation_jobs table (and its RLS policies)
DROP TABLE IF EXISTS config_generation_jobs CASCADE;
