-- Backfill eval_runs.metrics for existing rows after standardizing the
-- recalculate_eval_run_metrics() trigger function.
--
-- This does not change any score payloads. It only recomputes aggregate
-- metrics from the current eval_run_items.scores JSON.

WITH evaluator_stats AS (
    SELECT
        eri.run_id,
        score_entry.key AS evaluator_name,
        AVG((score_entry.value->>'score')::numeric) AS avg_score,
        MIN((score_entry.value->>'score')::numeric) AS min_score,
        MAX((score_entry.value->>'score')::numeric) AS max_score,
        COUNT(*)::int AS score_count
    FROM eval_run_items eri
    CROSS JOIN LATERAL jsonb_each(COALESCE(eri.scores::jsonb, '{}'::jsonb)) AS score_entry(key, value)
    WHERE score_entry.value->>'score' IS NOT NULL
      AND score_entry.value->>'score' ~ '^\d+\.?\d*$'
    GROUP BY eri.run_id, score_entry.key
),
per_run_metrics AS (
    SELECT
        er.id AS run_id,
        jsonb_build_object(
            'evaluators',
            COALESCE(
                (
                    SELECT jsonb_object_agg(
                        es.evaluator_name,
                        jsonb_build_object(
                            'avg_score', ROUND(es.avg_score, 3),
                            'min_score', ROUND(es.min_score, 3),
                            'max_score', ROUND(es.max_score, 3),
                            'count', es.score_count
                        )
                    )
                    FROM evaluator_stats es
                    WHERE es.run_id = er.id
                ),
                '{}'::jsonb
            ),
            'score_averages',
            COALESCE(
                (
                    SELECT jsonb_object_agg(
                        es.evaluator_name,
                        to_jsonb(ROUND(es.avg_score, 3))
                    )
                    FROM evaluator_stats es
                    WHERE es.run_id = er.id
                ),
                '{}'::jsonb
            ),
            'scored_items',
            COALESCE(
                (
                    SELECT COUNT(*)::int
                    FROM eval_run_items eri
                    WHERE eri.run_id = er.id
                      AND eri.scores IS NOT NULL
                      AND eri.scores::jsonb != '{}'::jsonb
                ),
                0
            ),
            'total_items',
            COALESCE(
                (
                    SELECT COUNT(*)::int
                    FROM eval_run_items eri
                    WHERE eri.run_id = er.id
                ),
                0
            )
        ) AS metrics
    FROM eval_runs er
)
UPDATE eval_runs er
SET metrics = prm.metrics,
    updated_at = NOW()
FROM per_run_metrics prm
WHERE er.id = prm.run_id;

COMMENT ON COLUMN eval_runs.metrics IS
'Canonical aggregate metrics derived from eval_run_items.scores. Includes evaluators.{name}.{avg_score,min_score,max_score,count} plus score_averages/scored_items/total_items.';
