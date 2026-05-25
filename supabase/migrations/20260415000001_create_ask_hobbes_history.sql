-- Create ask_hobbes_history table for persisting Ask Hobbes conversation queries
CREATE TABLE IF NOT EXISTS public.ask_hobbes_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    user_id UUID NOT NULL,
    prompt TEXT NOT NULL,
    response_content TEXT,
    evidence JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Index for efficient paginated queries by org, most recent first
CREATE INDEX IF NOT EXISTS idx_ask_hobbes_history_org_created
    ON public.ask_hobbes_history (organization_id, created_at DESC);

-- Enable Row Level Security
ALTER TABLE public.ask_hobbes_history ENABLE ROW LEVEL SECURITY;

-- RLS policy: users can view history entries from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'ask_hobbes_history'
          AND policyname = 'Users can view ask hobbes history from their organization'
    ) THEN
        CREATE POLICY "Users can view ask hobbes history from their organization"
            ON public.ask_hobbes_history
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- RLS policy: users can create history entries for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'ask_hobbes_history'
          AND policyname = 'Users can create ask hobbes history for their organization'
    ) THEN
        CREATE POLICY "Users can create ask hobbes history for their organization"
            ON public.ask_hobbes_history
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- RLS policy: users can delete history entries from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'ask_hobbes_history'
          AND policyname = 'Users can delete ask hobbes history from their organization'
    ) THEN
        CREATE POLICY "Users can delete ask hobbes history from their organization"
            ON public.ask_hobbes_history
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

COMMENT ON TABLE public.ask_hobbes_history IS
    'Persisted Ask Hobbes Q&A entries so conversation history survives page refresh.';
