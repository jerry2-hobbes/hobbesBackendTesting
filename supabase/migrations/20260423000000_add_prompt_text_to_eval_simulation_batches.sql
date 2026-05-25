-- Add prompt_text column to eval_simulation_batches
--
-- The optimization workflow previously carried the full system prompt
-- through Step Functions state (via config._prompt_text and step_data.prompt_text).
-- Large demo-agent prompts routinely exceed the 256 KB Step Functions state I/O
-- limit, surfacing as States.DataLimitExceeded on the SelectAndPrepare step.
--
-- The prompt is now persisted on the batch row and loaded by each workflow
-- step that needs it, keeping SFN state lean.
ALTER TABLE eval_simulation_batches
ADD COLUMN IF NOT EXISTS prompt_text TEXT;

COMMENT ON COLUMN eval_simulation_batches.prompt_text IS
  'Full system prompt text in effect for this workflow run. Persisted here '
  'instead of the Step Functions state to avoid the 256 KB payload limit. '
  'Updated to the approved prompt text when the user applies a reviewed prompt.';
