-- Replace include_set_ids/exclude_set_ids with select_criteria_keys on scoring runs.
-- With 1 active set per org and max 10 criteria, set-level filtering is
-- meaningless; criteria-level selection is the right granularity.

ALTER TABLE custom_eval_scoring_runs
    DROP COLUMN IF EXISTS include_set_ids,
    DROP COLUMN IF EXISTS exclude_set_ids,
    ADD COLUMN IF NOT EXISTS select_criteria_keys JSONB;

COMMENT ON COLUMN custom_eval_scoring_runs.select_criteria_keys IS
    'Optional list of criteria keys to score (null = all criteria from active set)';
