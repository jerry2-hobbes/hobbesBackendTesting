-- Add white-label identity and content columns to sales_agents table
-- These columns enable full customization of the AI sales agent prompts
-- All columns are nullable - NULL means use Hobbes defaults

-- White-label identity fields
ALTER TABLE sales_agents
ADD COLUMN IF NOT EXISTS agent_name TEXT,
ADD COLUMN IF NOT EXISTS company_name TEXT,
ADD COLUMN IF NOT EXISTS product_description TEXT,
ADD COLUMN IF NOT EXISTS contact_email TEXT;

-- White-label content section fields (full text blocks)
ALTER TABLE sales_agents
ADD COLUMN IF NOT EXISTS faq_content TEXT,
ADD COLUMN IF NOT EXISTS conversation_flow TEXT,
ADD COLUMN IF NOT EXISTS qualification_principles TEXT,
ADD COLUMN IF NOT EXISTS guardrails_content TEXT,
ADD COLUMN IF NOT EXISTS example_interactions TEXT;

-- Add comments for documentation
COMMENT ON COLUMN sales_agents.agent_name IS 'Agent persona name (default: Hobbes)';
COMMENT ON COLUMN sales_agents.company_name IS 'Company name used in prompts (default: org name or Hobbes)';
COMMENT ON COLUMN sales_agents.product_description IS 'Full text block describing what the product does';
COMMENT ON COLUMN sales_agents.contact_email IS 'Support contact email (default: team@hihobbes.com)';
COMMENT ON COLUMN sales_agents.faq_content IS 'Full FAQ section with Q&A about the product';
COMMENT ON COLUMN sales_agents.conversation_flow IS 'Full conversation flow/Golden Path scripts';
COMMENT ON COLUMN sales_agents.qualification_principles IS 'Qualification framework (SPICED, etc.)';
COMMENT ON COLUMN sales_agents.guardrails_content IS 'Custom guardrails, boundaries, error phrases';
COMMENT ON COLUMN sales_agents.example_interactions IS 'Example conversations and responses';
