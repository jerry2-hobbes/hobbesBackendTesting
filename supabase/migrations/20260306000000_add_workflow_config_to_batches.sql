-- Add workflow_config column to eval_simulation_batches
ALTER TABLE eval_simulation_batches
ADD COLUMN IF NOT EXISTS workflow_config JSONB;

COMMENT ON COLUMN eval_simulation_batches.workflow_config IS
  'Stores the optimization workflow orchestration request config (dataset mode, experiment params, optimizer params)';
