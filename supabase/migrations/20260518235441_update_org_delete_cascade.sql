-- Align org deletion constraints so DELETE FROM organizations cascades through
-- org-owned data instead of failing on NO ACTION foreign keys.
--
-- Replacement FKs are added NOT VALID to avoid long table scans under Supabase's
-- migration statement timeout. They still enforce all future writes. Existing
-- rows were already covered by the previous FK constraints in deployed schemas;
-- if desired, validate these constraints in a separate off-hours migration.

CREATE OR REPLACE FUNCTION pg_temp.set_fk_on_delete(
    child_table text,
    constraint_name text,
    child_columns text,
    parent_table text,
    parent_columns text,
    delete_action text
) RETURNS void AS $$
BEGIN
    IF to_regclass(format('public.%I', child_table)) IS NULL THEN
        RAISE NOTICE 'Skipping %.%: child table does not exist', child_table, constraint_name;
        RETURN;
    END IF;

    IF to_regclass(format('public.%I', parent_table)) IS NULL THEN
        RAISE NOTICE 'Skipping %.%: parent table does not exist', child_table, constraint_name;
        RETURN;
    END IF;

    EXECUTE format(
        'ALTER TABLE public.%I DROP CONSTRAINT IF EXISTS %I',
        child_table,
        constraint_name
    );
    EXECUTE format(
        'ALTER TABLE public.%I ADD CONSTRAINT %I FOREIGN KEY (%s) REFERENCES public.%I (%s) ON DELETE %s NOT VALID',
        child_table,
        constraint_name,
        child_columns,
        parent_table,
        parent_columns,
        delete_action
    );
END;
$$ LANGUAGE plpgsql;

-- Direct organization-owned tables.
SELECT pg_temp.set_fk_on_delete('api_keys', 'api_keys_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('ask_hobbes_history', 'ask_hobbes_history_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('baseline_score_aggregates', 'baseline_score_aggregates_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('baseline_trace_scores', 'baseline_trace_scores_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('company_profiles', 'company_profiles_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('custom_eval_score_aggregates', 'custom_eval_score_aggregates_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('custom_eval_scoring_runs', 'custom_eval_scoring_runs_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('custom_eval_scoring_schedules', 'custom_eval_scoring_schedules_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('custom_eval_sets', 'custom_eval_sets_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('custom_eval_trace_scores', 'custom_eval_trace_scores_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('eval_datasets', 'eval_datasets_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('eval_runs', 'eval_runs_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('eval_simulation_batches', 'eval_simulation_batches_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('extension_auth_tokens', 'extension_auth_tokens_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('hyperspell_credentials', 'hyperspell_credentials_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('knowledge_gap_analysis_runs', 'knowledge_gap_analysis_runs_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('knowledge_gap_analysis_schedules', 'knowledge_gap_analysis_schedules_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('knowledge_gap_raw_findings', 'knowledge_gap_raw_findings_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('knowledge_gap_summaries', 'knowledge_gap_summaries_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('knowledge_sources', 'knowledge_sources_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('optimization_pipeline_schedules', 'optimization_pipeline_schedules_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('organization_invitations', 'organization_invitations_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('organization_members', 'organization_members_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('organization_scraping_metadata', 'organization_scraping_metadata_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('session_recordings', 'session_recordings_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('walkthroughs', 'walkthroughs_organization_id_fkey', 'organization_id', 'organizations', 'id', 'CASCADE');

-- Indirect children that should be removed with their parent.
SELECT pg_temp.set_fk_on_delete('eval_dataset_items', 'eval_dataset_items_dataset_id_fkey', 'dataset_id', 'eval_datasets', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('eval_run_items', 'eval_run_items_run_id_fkey', 'run_id', 'eval_runs', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('eval_runs', 'eval_runs_dataset_id_fkey', 'dataset_id', 'eval_datasets', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('knowledge_gap_raw_findings', 'knowledge_gap_raw_findings_run_id_fkey', 'run_id', 'knowledge_gap_analysis_runs', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('organization_scraped_urls', 'organization_scraped_urls_scraping_metadata_id_fkey', 'scraping_metadata_id', 'organization_scraping_metadata', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('processed_pages', 'processed_pages_knowledge_source_id_fkey', 'knowledge_source_id', 'knowledge_sources', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('session_insights', 'session_insights_session_recording_id_fkey', 'session_recording_id', 'session_recordings', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('session_token_usage', 'session_token_usage_session_recording_id_fkey', 'session_recording_id', 'session_recordings', 'id', 'CASCADE');
SELECT pg_temp.set_fk_on_delete('session_transcript_entries', 'session_transcript_entries_session_recording_id_fkey', 'session_recording_id', 'session_recordings', 'id', 'CASCADE');

-- Nullable historical links are preserved when their parent is deleted outside
-- of an organization delete.
SELECT pg_temp.set_fk_on_delete('custom_eval_scoring_runs', 'custom_eval_scoring_runs_schedule_id_fkey', 'schedule_id', 'custom_eval_scoring_schedules', 'id', 'SET NULL');
SELECT pg_temp.set_fk_on_delete('knowledge_gap_analysis_runs', 'knowledge_gap_analysis_runs_schedule_id_fkey', 'schedule_id', 'knowledge_gap_analysis_schedules', 'id', 'SET NULL');
SELECT pg_temp.set_fk_on_delete('knowledge_gap_summaries', 'knowledge_gap_summaries_run_id_fkey', 'run_id', 'knowledge_gap_analysis_runs', 'id', 'SET NULL');
