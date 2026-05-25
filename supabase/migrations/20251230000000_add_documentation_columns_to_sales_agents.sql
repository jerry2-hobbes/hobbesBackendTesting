-- Add documentation control columns to sales_agents table
-- use_documentation: Toggle to enable/disable documentation in agent prompt
-- documentation_instructions: Customer-specific instructions for how to use docs

ALTER TABLE sales_agents
ADD COLUMN IF NOT EXISTS use_documentation BOOLEAN DEFAULT FALSE,
ADD COLUMN IF NOT EXISTS documentation_instructions TEXT;

-- Add comment for documentation
COMMENT ON COLUMN sales_agents.use_documentation IS 'Whether to include documentation catalog in agent prompt';
COMMENT ON COLUMN sales_agents.documentation_instructions IS 'Customer-specific instructions for documentation usage (categories, priorities, when to show docs vs videos, etc.)';
