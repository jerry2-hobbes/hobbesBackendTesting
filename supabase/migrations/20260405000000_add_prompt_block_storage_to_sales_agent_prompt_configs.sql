ALTER TABLE public.sales_agent_prompt_configs
    ADD COLUMN IF NOT EXISTS company_prompt_body TEXT,
    ADD COLUMN IF NOT EXISTS tools_policy_prompt TEXT,
    ADD COLUMN IF NOT EXISTS prompt_block_migration_metadata JSONB;

COMMENT ON COLUMN public.sales_agent_prompt_configs.company_prompt_body IS
    'Customer-editable middle prompt body migrated from compiled Langfuse prompts.';

COMMENT ON COLUMN public.sales_agent_prompt_configs.tools_policy_prompt IS
    'Stored tools/action-policy block migrated from compiled Langfuse prompts.';

COMMENT ON COLUMN public.sales_agent_prompt_configs.prompt_block_migration_metadata IS
    'Audit metadata for prompt-block migration, including Langfuse source prompt/version and validation results.';
