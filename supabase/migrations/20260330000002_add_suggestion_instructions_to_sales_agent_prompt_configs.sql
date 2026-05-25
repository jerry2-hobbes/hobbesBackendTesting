ALTER TABLE public.sales_agent_prompt_configs
    ADD COLUMN IF NOT EXISTS suggestion_instructions TEXT;

COMMENT ON COLUMN public.sales_agent_prompt_configs.suggestion_instructions IS
    'Company-specific rules for how suggestion pills should guide the conversation.';
