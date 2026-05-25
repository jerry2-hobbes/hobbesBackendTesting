ALTER TABLE public.sales_agents
ADD COLUMN IF NOT EXISTS voice_settings JSONB;

COMMENT ON COLUMN public.sales_agents.voice_settings IS
$$Per-agent voice configuration including voice_id, speed, and emotion.$$;

CREATE TABLE IF NOT EXISTS public.sales_agent_voice_revisions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sales_agent_id UUID NOT NULL REFERENCES public.sales_agents(id) ON DELETE CASCADE,
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    changed_by_user_id UUID REFERENCES public.users(id) ON DELETE SET NULL,
    voice_settings JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_sales_agent_voice_revisions_sales_agent_id
    ON public.sales_agent_voice_revisions (sales_agent_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_sales_agent_voice_revisions_organization_id
    ON public.sales_agent_voice_revisions (organization_id, created_at DESC);
