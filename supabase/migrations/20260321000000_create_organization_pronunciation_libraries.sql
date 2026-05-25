CREATE TABLE IF NOT EXISTS public.organization_pronunciation_libraries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL UNIQUE REFERENCES public.organizations(id) ON DELETE CASCADE,
    cartesia_dict_id TEXT NULL,
    entries JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_by_user_id UUID NULL REFERENCES public.users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE public.organization_pronunciation_libraries IS
'Per-organization pronunciation library synchronized to a Cartesia pronunciation dictionary.';

COMMENT ON COLUMN public.organization_pronunciation_libraries.entries IS
'Normalized list of pronunciation entries as objects: { text, alias }.';

CREATE INDEX IF NOT EXISTS idx_org_pronunciation_libraries_org
    ON public.organization_pronunciation_libraries (organization_id);

CREATE INDEX IF NOT EXISTS idx_org_pronunciation_libraries_cartesia_dict
    ON public.organization_pronunciation_libraries (cartesia_dict_id);
