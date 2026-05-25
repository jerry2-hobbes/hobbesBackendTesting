ALTER TABLE public.sales_agent_prompt_configs
    ADD COLUMN IF NOT EXISTS conversation_control_mode TEXT NOT NULL DEFAULT 'balanced';

UPDATE public.sales_agent_prompt_configs
SET conversation_control_mode = 'balanced'
WHERE conversation_control_mode IS NULL
   OR conversation_control_mode NOT IN ('exploratory', 'balanced', 'directive');

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'sales_agent_prompt_configs_conversation_control_mode_check'
    ) THEN
        ALTER TABLE public.sales_agent_prompt_configs
            ADD CONSTRAINT sales_agent_prompt_configs_conversation_control_mode_check
            CHECK (conversation_control_mode IN ('exploratory', 'balanced', 'directive'));
    END IF;
END $$;

COMMENT ON COLUMN public.sales_agent_prompt_configs.conversation_control_mode IS
    'Controls how strongly the demo agent leads the conversation: exploratory, balanced, or directive.';
