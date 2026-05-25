-- Consolidate sales-agent prompt/research columns used by current branch behavior.
-- Supersedes:
--   - 20250209120000_add_partners_clients_security.sql
--   - 20260203000000_add_company_specific_fields_to_sales_agents.sql
--   - 20260210000000_refactor_sales_agent_columns.sql
--   - 20260217010000_add_company_section_columns_to_sales_agents.sql

ALTER TABLE public.sales_agents
ADD COLUMN IF NOT EXISTS demo_selection_guidance TEXT,
ADD COLUMN IF NOT EXISTS pricing_competitors_content TEXT,
ADD COLUMN IF NOT EXISTS brand_personality_content TEXT,
ADD COLUMN IF NOT EXISTS pricing_summary TEXT,
ADD COLUMN IF NOT EXISTS pricing_disclosure_status TEXT,
ADD COLUMN IF NOT EXISTS competitor_positioning TEXT,
ADD COLUMN IF NOT EXISTS icp_criteria TEXT,
ADD COLUMN IF NOT EXISTS features TEXT,
ADD COLUMN IF NOT EXISTS use_cases TEXT,
ADD COLUMN IF NOT EXISTS partners TEXT,
ADD COLUMN IF NOT EXISTS clients TEXT,
ADD COLUMN IF NOT EXISTS privacy_compliance TEXT;

-- Backfill new canonical column if legacy security_privacy exists in older environments.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'sales_agents'
          AND column_name = 'security_privacy'
    ) THEN
        UPDATE public.sales_agents
        SET privacy_compliance = COALESCE(privacy_compliance, security_privacy)
        WHERE security_privacy IS NOT NULL;
    END IF;
END$$;

COMMENT ON COLUMN public.sales_agents.demo_selection_guidance IS
'Company-specific rules for mapping discovery signals to demo choices';
COMMENT ON COLUMN public.sales_agents.pricing_competitors_content IS
'Company-specific pricing posture and competitor-handling guidance';
COMMENT ON COLUMN public.sales_agents.brand_personality_content IS
'Company-specific voice and tone instructions layered onto base personality';
COMMENT ON COLUMN public.sales_agents.pricing_summary IS
'Brief pricing model summary from public research';
COMMENT ON COLUMN public.sales_agents.pricing_disclosure_status IS
'One of: publicly_available, contact_sales, not_disclosed';
COMMENT ON COLUMN public.sales_agents.competitor_positioning IS
'Key competitor names for factual comparison handling';
COMMENT ON COLUMN public.sales_agents.icp_criteria IS
'Ideal customer profile criteria for qualification/booking guidance';
COMMENT ON COLUMN public.sales_agents.features IS
'Key product features from company research';
COMMENT ON COLUMN public.sales_agents.use_cases IS
'Primary use cases and scenarios from company research';
COMMENT ON COLUMN public.sales_agents.partners IS
'Partners, sponsors, or strategic alliances from company research';
COMMENT ON COLUMN public.sales_agents.clients IS
'Notable customers, client logos, or case study references';
COMMENT ON COLUMN public.sales_agents.privacy_compliance IS
'Security certifications and compliance standards (for example SOC 2, ISO 27001, GDPR, HIPAA).';
