ALTER TABLE sales_agents ADD COLUMN staging_slug TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS sales_agents_staging_slug_unique
  ON public.sales_agents (staging_slug)
  WHERE staging_slug IS NOT NULL;
