ALTER TABLE public.sales_agent_prompt_configs
    ADD COLUMN IF NOT EXISTS auto_suggestions_enabled BOOLEAN NOT NULL DEFAULT TRUE;

COMMENT ON COLUMN public.sales_agent_prompt_configs.auto_suggestions_enabled IS
    'Whether follow-up suggestion pills are generated during live sessions for this org.';
