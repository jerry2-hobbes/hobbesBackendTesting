-- Migration: Create Accounts Tables and Account-Level Aggregations
-- Description: Adds the `accounts` table (org-scoped, keyed by registrable email domain),
--              extends `people_profiles` with `account_domain` and per-person rolling
--              `summary_markdown`, and creates supporting indexes + RLS policies.
-- Date: 2026-04-30

BEGIN;

-- ============================================================================
-- accounts table
-- ============================================================================

CREATE TABLE IF NOT EXISTS accounts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    account_domain TEXT NOT NULL,
    company_name TEXT,
    enrichment_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (enrichment_status IN ('pending', 'enriched', 'failed')),

    -- Denormalized aggregates (recomputed on upsert_after_session)
    total_users INTEGER NOT NULL DEFAULT 0,
    total_sessions INTEGER NOT NULL DEFAULT 0,
    booked_sessions INTEGER NOT NULL DEFAULT 0,
    total_time_spent_seconds BIGINT NOT NULL DEFAULT 0,
    high_intent_users INTEGER NOT NULL DEFAULT 0,
    qualified_users INTEGER NOT NULL DEFAULT 0,
    last_seen_at TIMESTAMPTZ,

    -- LLM rolling summary
    summary_markdown TEXT,

    -- Timestamps
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- One account per (org, domain) pair
    UNIQUE(organization_id, account_domain)
);

COMMENT ON TABLE accounts IS 'Account-level aggregation of People grouped by registrable email domain (e.g. salesforce.com). Org-scoped.';
COMMENT ON COLUMN accounts.account_domain IS 'Registrable domain via tldextract (e.g. emea.salesforce.com -> salesforce.com). Always populated.';
COMMENT ON COLUMN accounts.enrichment_status IS 'pending | enriched | failed — gates re-enrichment retries.';
COMMENT ON COLUMN accounts.summary_markdown IS 'LLM-generated rolling analytics summary; auto-regenerated after every session.';

CREATE INDEX IF NOT EXISTS accounts_org_last_seen_idx
    ON accounts(organization_id, last_seen_at DESC NULLS LAST);

-- updated_at trigger
CREATE OR REPLACE FUNCTION update_accounts_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER update_accounts_updated_at
    BEFORE UPDATE ON accounts
    FOR EACH ROW
    EXECUTE FUNCTION update_accounts_updated_at();

-- ============================================================================
-- people_profiles: add account_domain (nullable, app-populated via tldextract)
--                   and per-person rolling summary_markdown.
-- ============================================================================

ALTER TABLE people_profiles
    ADD COLUMN IF NOT EXISTS account_domain TEXT,
    ADD COLUMN IF NOT EXISTS summary_markdown TEXT;

COMMENT ON COLUMN people_profiles.account_domain IS
    'Registrable email domain (tldextract). NULL by design for free providers (gmail/outlook/etc.) — those people do not roll up to any account.';
COMMENT ON COLUMN people_profiles.summary_markdown IS
    'LLM-generated per-person rolling narrative; auto-regenerated after every session.';

CREATE INDEX IF NOT EXISTS people_profiles_org_account_domain_idx
    ON people_profiles(organization_id, account_domain);

-- ============================================================================
-- Row Level Security for accounts
-- ============================================================================

ALTER TABLE accounts ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view accounts for their org" ON accounts
    FOR SELECT USING (organization_id IN (
        SELECT organization_id FROM organization_members WHERE user_id = auth.uid()
    ));

CREATE POLICY "Service role can manage accounts" ON accounts
    FOR ALL USING (true);

COMMIT;
