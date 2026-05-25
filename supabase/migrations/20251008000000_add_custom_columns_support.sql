-- Migration: Add support for formula and enrichment columns in explorer views
-- Created: 2025-10-08
-- Matches frontend ExplorerViewColumn TypeScript interface exactly

-- Add new columns to explorer_view_columns table for custom column metadata
ALTER TABLE explorer_view_columns
ADD COLUMN IF NOT EXISTS label TEXT,
ADD COLUMN IF NOT EXISTS type TEXT,
ADD COLUMN IF NOT EXISTS mode TEXT,
ADD COLUMN IF NOT EXISTS path TEXT,
ADD COLUMN IF NOT EXISTS expr TEXT,
ADD COLUMN IF NOT EXISTS formatter TEXT,
ADD COLUMN IF NOT EXISTS validator TEXT,
ADD COLUMN IF NOT EXISTS enrichment JSONB;

-- Add comments for documentation
COMMENT ON COLUMN explorer_view_columns.label IS 'Custom display label for the column';
COMMENT ON COLUMN explorer_view_columns.type IS 'Data type: text, badge, number, percent, date, datetime, tag[], link, json';
COMMENT ON COLUMN explorer_view_columns.mode IS 'Column mode: raw, formula, manual, enrichment';
COMMENT ON COLUMN explorer_view_columns.path IS 'Data path for raw mode columns (e.g., "user.email")';
COMMENT ON COLUMN explorer_view_columns.expr IS 'JavaScript expression for formula mode columns';
COMMENT ON COLUMN explorer_view_columns.formatter IS 'Display formatter: duration_s, percent_0, ms, currency_usd_cents';
COMMENT ON COLUMN explorer_view_columns.validator IS 'Validation rule: range_0_1, nonempty, email, url';
COMMENT ON COLUMN explorer_view_columns.enrichment IS 'Enrichment configuration (LLM or Fetch): {provider, prompt, max_tokens, schema, endpoint, method, map_inputs, map_output, guard, cache_ttl_seconds}';

-- Add check constraints for data integrity
ALTER TABLE explorer_view_columns
ADD CONSTRAINT check_mode_values
CHECK (mode IS NULL OR mode IN ('raw', 'formula', 'manual', 'enrichment'));

ALTER TABLE explorer_view_columns
ADD CONSTRAINT check_formula_has_expr
CHECK ((mode != 'formula') OR (mode = 'formula' AND expr IS NOT NULL));

ALTER TABLE explorer_view_columns
ADD CONSTRAINT check_enrichment_has_config
CHECK ((mode != 'enrichment') OR (mode = 'enrichment' AND enrichment IS NOT NULL));

-- Create indexes for performance
CREATE INDEX IF NOT EXISTS idx_explorer_view_columns_mode
ON explorer_view_columns(mode)
WHERE mode IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_explorer_view_columns_enrichment_provider
ON explorer_view_columns((enrichment->>'provider'))
WHERE mode = 'enrichment' AND enrichment IS NOT NULL;
