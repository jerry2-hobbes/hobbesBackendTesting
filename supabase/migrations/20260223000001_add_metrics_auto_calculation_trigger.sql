-- Add automatic metrics calculation trigger for eval_runs
-- This trigger automatically recalculates run-level aggregate metrics whenever item scores are updated

-- Normalize legacy environments where scores was created as JSON instead of JSONB.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'eval_run_items'
          AND column_name = 'scores'
          AND data_type = 'json'
    ) THEN
        ALTER TABLE eval_run_items
        ALTER COLUMN scores TYPE JSONB
        USING scores::jsonb;
    END IF;
END$$;

-- Function to recalculate metrics for a run
CREATE OR REPLACE FUNCTION recalculate_eval_run_metrics()
RETURNS TRIGGER AS $$
DECLARE
    v_run_id UUID;
    v_metrics JSONB;
    v_evaluator TEXT;
    v_scores NUMERIC[];
    v_avg_score NUMERIC;
    v_all_evaluators TEXT[];
    v_total_items INT;
    v_completed_items INT;
BEGIN
    -- Get the run_id from the updated row
    v_run_id := NEW.run_id;
    
    -- Initialize metrics object
    v_metrics := '{}'::jsonb;
    
    -- Get all unique evaluator names across all items in this run
    -- This handles the nested JSONB structure: {"evaluator_name": {"score": 0.85, "reasoning": "..."}}
    SELECT ARRAY_AGG(DISTINCT evaluator)
    INTO v_all_evaluators
    FROM eval_run_items,
         jsonb_each(scores::jsonb) AS s(evaluator, data)
    WHERE run_id = v_run_id
      AND scores IS NOT NULL;
    
    -- Calculate average score for each evaluator
    IF v_all_evaluators IS NOT NULL THEN
        FOREACH v_evaluator IN ARRAY v_all_evaluators
        LOOP
            -- Extract all scores for this evaluator
            SELECT ARRAY_AGG((scores->v_evaluator->>'score')::numeric)
            INTO v_scores
            FROM eval_run_items
            WHERE run_id = v_run_id
              AND scores IS NOT NULL
              AND scores::jsonb ? v_evaluator
              AND scores->v_evaluator->>'score' IS NOT NULL
              AND scores->v_evaluator->>'score' ~ '^\d+\.?\d*$';  -- Validate numeric
            
            -- Calculate average if we have scores
            IF v_scores IS NOT NULL AND array_length(v_scores, 1) > 0 THEN
                SELECT AVG(score)
                INTO v_avg_score
                FROM unnest(v_scores) AS score;
                
                -- Add to metrics JSON with only avg_score
                v_metrics := jsonb_set(
                    v_metrics,
                    ARRAY[v_evaluator],
                    jsonb_build_object('avg_score', ROUND(v_avg_score::numeric, 3))
                );
            END IF;
        END LOOP;
    END IF;
    
    -- Update the run with calculated metrics
    UPDATE eval_runs
    SET metrics = v_metrics,
        updated_at = NOW()
    WHERE id = v_run_id;
    
    -- Check if all items are completed and update run status
    SELECT 
        COUNT(*),
        COUNT(*) FILTER (WHERE status = 'completed')
    INTO v_total_items, v_completed_items
    FROM eval_run_items
    WHERE run_id = v_run_id;
    
    -- If all items completed and run is not already completed, mark it as completed
    IF v_total_items > 0 AND v_total_items = v_completed_items THEN
        UPDATE eval_runs
        SET status = 'completed',
            completed_at = NOW()
        WHERE id = v_run_id
          AND status != 'completed';  -- Avoid unnecessary updates
          
        -- Log completion
        RAISE NOTICE 'Run % completed with all % items scored', v_run_id, v_total_items;
    END IF;
    
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Recreate triggers safely for idempotent runs.
DROP TRIGGER IF EXISTS eval_run_items_scores_updated_trigger ON eval_run_items;
DROP TRIGGER IF EXISTS eval_run_items_status_completed_trigger ON eval_run_items;

-- Create trigger that fires after scores are updated
CREATE TRIGGER eval_run_items_scores_updated_trigger
AFTER UPDATE OF scores ON eval_run_items
FOR EACH ROW
WHEN (
    NEW.scores IS NOT NULL
    AND (
        COALESCE(OLD.scores::jsonb, '{}'::jsonb)
        IS DISTINCT FROM
        COALESCE(NEW.scores::jsonb, '{}'::jsonb)
    )
)
EXECUTE FUNCTION recalculate_eval_run_metrics();

-- Also trigger on status change to 'completed' (in case scores were set before status)
CREATE TRIGGER eval_run_items_status_completed_trigger
AFTER UPDATE OF status ON eval_run_items
FOR EACH ROW
WHEN (NEW.status = 'completed' AND OLD.status != 'completed')
EXECUTE FUNCTION recalculate_eval_run_metrics();

-- Create index for performance (if it doesn't exist)
CREATE INDEX IF NOT EXISTS idx_eval_run_items_run_id_scores 
ON eval_run_items(run_id) 
WHERE scores IS NOT NULL;

-- Add index for trace_id lookups (commonly used for score updates)
CREATE INDEX IF NOT EXISTS idx_eval_run_items_trace_id
ON eval_run_items(trace_id)
WHERE trace_id IS NOT NULL;

-- Add comment for documentation
COMMENT ON FUNCTION recalculate_eval_run_metrics() IS 
'Automatically recalculates aggregate metrics (avg, min, max scores) for eval runs whenever item scores are updated. Also updates run status to completed when all items are done.';

COMMENT ON TRIGGER eval_run_items_scores_updated_trigger ON eval_run_items IS
'Automatically recalculates run metrics when item scores are updated.';

COMMENT ON TRIGGER eval_run_items_status_completed_trigger ON eval_run_items IS
'Recalculates run metrics when item status changes to completed (backup trigger for score updates).';
