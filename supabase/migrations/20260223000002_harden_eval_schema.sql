-- Consolidated eval schema hardening migration.
-- Supersedes:
--   - 20260215000000_make_eval_run_item_dataset_item_nullable.sql
--   - 20260219000000_add_eval_dataset_uniqueness_guards.sql
--
-- NOTE: This repository currently applies eval migrations from 20260223000000 onward,
-- and this migration is intended for environments that have not applied the superseded
-- migrations above.

-- -----------------------------------------------------------------------------
-- 0) Allow LangFuse-only experiment runs without local dataset item mirrors
-- -----------------------------------------------------------------------------
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'eval_run_items'
          AND column_name = 'dataset_item_id'
    ) THEN
        ALTER TABLE eval_run_items
        ALTER COLUMN dataset_item_id DROP NOT NULL;

        COMMENT ON COLUMN eval_run_items.dataset_item_id IS
            'FK to eval_dataset_items. Nullable for experiments using LangFuse datasets directly without local dataset records.';
    END IF;
END$$;

-- -----------------------------------------------------------------------------
-- 1) De-duplicate eval_datasets by (organization_id, name)
-- -----------------------------------------------------------------------------
CREATE TEMP TABLE tmp_eval_dataset_dupes_name ON COMMIT DROP AS
SELECT id, keep_id
FROM (
    SELECT
        id,
        first_value(id) OVER (
            PARTITION BY organization_id, name
            ORDER BY created_at ASC, id ASC
        ) AS keep_id
    FROM eval_datasets
) ranked
WHERE id <> keep_id;

UPDATE eval_dataset_items i
SET dataset_id = d.keep_id
FROM tmp_eval_dataset_dupes_name d
WHERE i.dataset_id = d.id;

UPDATE eval_runs r
SET dataset_id = d.keep_id
FROM tmp_eval_dataset_dupes_name d
WHERE r.dataset_id = d.id;

DELETE FROM eval_datasets ed
USING tmp_eval_dataset_dupes_name d
WHERE ed.id = d.id;

DROP TABLE IF EXISTS tmp_eval_dataset_dupes_name;

-- -----------------------------------------------------------------------------
-- 2) De-duplicate eval_datasets by (organization_id, langfuse_dataset_id)
--    Only applies when langfuse_dataset_id is present.
-- -----------------------------------------------------------------------------
CREATE TEMP TABLE tmp_eval_dataset_dupes_langfuse ON COMMIT DROP AS
SELECT id, keep_id
FROM (
    SELECT
        id,
        first_value(id) OVER (
            PARTITION BY organization_id, langfuse_dataset_id
            ORDER BY created_at ASC, id ASC
        ) AS keep_id
    FROM eval_datasets
    WHERE langfuse_dataset_id IS NOT NULL
) ranked
WHERE id <> keep_id;

UPDATE eval_dataset_items i
SET dataset_id = d.keep_id
FROM tmp_eval_dataset_dupes_langfuse d
WHERE i.dataset_id = d.id;

UPDATE eval_runs r
SET dataset_id = d.keep_id
FROM tmp_eval_dataset_dupes_langfuse d
WHERE r.dataset_id = d.id;

DELETE FROM eval_datasets ed
USING tmp_eval_dataset_dupes_langfuse d
WHERE ed.id = d.id;

DROP TABLE IF EXISTS tmp_eval_dataset_dupes_langfuse;

-- -----------------------------------------------------------------------------
-- 3) De-duplicate eval_dataset_items by (dataset_id, langfuse_item_id)
--    Only applies when langfuse_item_id is present.
-- -----------------------------------------------------------------------------
CREATE TEMP TABLE tmp_eval_dataset_item_dupes ON COMMIT DROP AS
SELECT id, keep_id
FROM (
    SELECT
        id,
        first_value(id) OVER (
            PARTITION BY dataset_id, langfuse_item_id
            ORDER BY created_at ASC, id ASC
        ) AS keep_id
    FROM eval_dataset_items
    WHERE langfuse_item_id IS NOT NULL
) ranked
WHERE id <> keep_id;

UPDATE eval_run_items ri
SET dataset_item_id = d.keep_id
FROM tmp_eval_dataset_item_dupes d
WHERE ri.dataset_item_id = d.id;

DELETE FROM eval_dataset_items edi
USING tmp_eval_dataset_item_dupes d
WHERE edi.id = d.id;

DROP TABLE IF EXISTS tmp_eval_dataset_item_dupes;

-- -----------------------------------------------------------------------------
-- 4) Add uniqueness guards
-- -----------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'uq_eval_datasets_org_name'
          AND conrelid = 'eval_datasets'::regclass
    ) THEN
        ALTER TABLE eval_datasets
            ADD CONSTRAINT uq_eval_datasets_org_name
            UNIQUE (organization_id, name);
    END IF;
END$$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_eval_datasets_org_langfuse_dataset_id
    ON eval_datasets (organization_id, langfuse_dataset_id)
    WHERE langfuse_dataset_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_eval_dataset_items_dataset_langfuse_item_id
    ON eval_dataset_items (dataset_id, langfuse_item_id)
    WHERE langfuse_item_id IS NOT NULL;
