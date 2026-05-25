-- Context packs: pre-configured context bundles for personalized demo links
CREATE TABLE IF NOT EXISTS context_packs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    context_text TEXT,          -- additional context injected into the agent prompt
    prefill_name TEXT,          -- pre-filled visitor name
    prefill_email TEXT,         -- pre-filled visitor email
    prefill_phone TEXT,         -- pre-filled visitor phone number
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Index for fast org-scoped lookups
CREATE INDEX IF NOT EXISTS idx_context_packs_organization_id ON context_packs(organization_id);

-- RLS policies
ALTER TABLE context_packs ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view context packs in their organization"
    ON context_packs FOR SELECT
    USING (organization_id IN (
        SELECT organization_id FROM organization_members WHERE user_id = auth.uid()
    ));

CREATE POLICY "Users can manage context packs in their organization"
    ON context_packs FOR ALL
    USING (organization_id IN (
        SELECT organization_id FROM organization_members WHERE user_id = auth.uid()
    ));
