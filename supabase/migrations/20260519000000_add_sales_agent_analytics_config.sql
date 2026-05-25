ALTER TABLE sales_agents
  ADD COLUMN IF NOT EXISTS browser_analytics_enabled boolean NOT NULL DEFAULT true,
  ADD COLUMN IF NOT EXISTS standalone_container_type text NOT NULL DEFAULT 'none',
  ADD COLUMN IF NOT EXISTS standalone_container_id text;

ALTER TABLE sales_agents
  DROP CONSTRAINT IF EXISTS sales_agents_standalone_container_type_check;

ALTER TABLE sales_agents
  ADD CONSTRAINT sales_agents_standalone_container_type_check
  CHECK (standalone_container_type IN ('none', 'gtm'));
