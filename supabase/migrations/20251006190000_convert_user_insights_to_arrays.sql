-- Convert user_rows.opportunities and user_rows.struggles from TEXT to TEXT[]
-- Includes best-effort conversion of existing text into arrays.

BEGIN;

-- Ensure columns exist (created by earlier migration 20251002000000_add_user_insights_columns.sql)
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'user_rows' AND column_name = 'opportunities'
  ) THEN
    ALTER TABLE public.user_rows ADD COLUMN opportunities TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'user_rows' AND column_name = 'struggles'
  ) THEN
    ALTER TABLE public.user_rows ADD COLUMN struggles TEXT;
  END IF;
END $$;

-- Convert opportunities to text[]
ALTER TABLE public.user_rows
  ALTER COLUMN opportunities TYPE text[] USING (
    CASE
      WHEN opportunities IS NULL THEN NULL
      WHEN opportunities ~ '^\\s*\[' THEN string_to_array(trim(both '[]' from opportunities), ',')
      WHEN opportunities LIKE '%\n%' THEN regexp_split_to_array(opportunities, E'\\s*\\n\\s*')
      WHEN opportunities LIKE '%•%' THEN regexp_split_to_array(opportunities, E'\\s*•\\s*')
      WHEN opportunities LIKE '%,%' THEN regexp_split_to_array(opportunities, E'\\s*,\\s*')
      ELSE ARRAY[opportunities]
    END
  );

-- Convert struggles to text[]
ALTER TABLE public.user_rows
  ALTER COLUMN struggles TYPE text[] USING (
    CASE
      WHEN struggles IS NULL THEN NULL
      WHEN struggles ~ '^\\s*\[' THEN string_to_array(trim(both '[]' from struggles), ',')
      WHEN struggles LIKE '%\n%' THEN regexp_split_to_array(struggles, E'\\s*\\n\\s*')
      WHEN struggles LIKE '%•%' THEN regexp_split_to_array(struggles, E'\\s*•\\s*')
      WHEN struggles LIKE '%,%' THEN regexp_split_to_array(struggles, E'\\s*,\\s*')
      ELSE ARRAY[struggles]
    END
  );

COMMENT ON COLUMN public.user_rows.opportunities IS 'LLM-identified opportunities (array of short strings)';
COMMENT ON COLUMN public.user_rows.struggles IS 'LLM-identified struggles (array of short strings)';

COMMIT;

