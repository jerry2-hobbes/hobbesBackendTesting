-- Standardize eval_runs.metrics into a single shape regardless of how
-- eval_run_items.scores are written.

CREATE OR REPLACE FUNCTION recalculate_eval_run_metrics()
RETURNS TRIGGER AS $$
DECLARE
    v_run_id UUID;
    v_metrics JSONB;
    v_evaluator TEXT;
    v_scores NUMERIC[];
    v_avg_score NUMERIC;
    v_min_score NUMERIC;
    v_max_score NUMERIC;
    v_count INT;
    v_all_evaluators TEXT[];
    v_total_items INT;
    v_completed_items INT;
    v_scored_items INT;
    v_score_averages JSONB;
BEGIN
    v_run_id := NEW.run_id;
    v_metrics := '{}'::jsonb;
    v_score_averages := '{}'::jsonb;

    SELECT ARRAY_AGG(DISTINCT evaluator)
    INTO v_all_evaluators
    FROM eval_run_items,
         jsonb_each(COALESCE(scores::jsonb, '{}'::jsonb)) AS s(evaluator, data)
    WHERE run_id = v_run_id
      AND scores IS NOT NULL;

    IF v_all_evaluators IS NOT NULL THEN
        FOREACH v_evaluator IN ARRAY v_all_evaluators
        LOOP
            SELECT ARRAY_AGG((scores->v_evaluator->>'score')::numeric)
            INTO v_scores
            FROM eval_run_items
            WHERE run_id = v_run_id
              AND scores IS NOT NULL
              AND scores::jsonb ? v_evaluator
              AND scores->v_evaluator->>'score' IS NOT NULL
              AND scores->v_evaluator->>'score' ~ '^\d+\.?\d*$';

            IF v_scores IS NOT NULL AND array_length(v_scores, 1) > 0 THEN
                SELECT
                    AVG(score),
                    MIN(score),
                    MAX(score),
                    COUNT(*)
                INTO v_avg_score, v_min_score, v_max_score, v_count
                FROM unnest(v_scores) AS score;

                v_metrics := jsonb_set(
                    v_metrics,
                    ARRAY['evaluators', v_evaluator],
                    jsonb_build_object(
                        'avg_score', ROUND(v_avg_score::numeric, 3),
                        'min_score', ROUND(v_min_score::numeric, 3),
                        'max_score', ROUND(v_max_score::numeric, 3),
                        'count', v_count
                    ),
                    true
                );
                v_score_averages := jsonb_set(
                    v_score_averages,
                    ARRAY[v_evaluator],
                    to_jsonb(ROUND(v_avg_score::numeric, 3)),
                    true
                );
            END IF;
        END LOOP;
    END IF;

    SELECT COUNT(*),
           COUNT(*) FILTER (WHERE status = 'completed'),
           COUNT(*) FILTER (
               WHERE scores IS NOT NULL
                 AND scores::jsonb != '{}'::jsonb
           )
    INTO v_total_items, v_completed_items, v_scored_items
    FROM eval_run_items
    WHERE run_id = v_run_id;

    v_metrics := v_metrics || jsonb_build_object(
        'score_averages', v_score_averages,
        'scored_items', v_scored_items,
        'total_items', v_total_items
    );

    UPDATE eval_runs
    SET metrics = v_metrics,
        updated_at = NOW()
    WHERE id = v_run_id;

    IF v_total_items > 0 AND v_total_items = v_completed_items THEN
        UPDATE eval_runs
        SET status = 'completed',
            completed_at = NOW()
        WHERE id = v_run_id
          AND status != 'completed';
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

COMMENT ON FUNCTION recalculate_eval_run_metrics() IS
'Calculates canonical eval_runs.metrics with evaluators.{name}.{avg_score,min_score,max_score,count} plus score_averages/scored_items/total_items.';
