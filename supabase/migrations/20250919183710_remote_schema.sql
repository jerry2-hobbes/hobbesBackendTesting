
-- stripped: \restrict xkKEWJjN0PDB10HvtDjWnokCG2HcXJRTByonaVw6ZpHpoBs01D1qeBYeoEKbDhf


SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;


COMMENT ON SCHEMA "public" IS 'standard public schema';



CREATE EXTENSION IF NOT EXISTS "pg_graphql" WITH SCHEMA "graphql";






CREATE EXTENSION IF NOT EXISTS "pg_stat_statements" WITH SCHEMA "extensions";






CREATE EXTENSION IF NOT EXISTS "pgcrypto" WITH SCHEMA "extensions";






CREATE EXTENSION IF NOT EXISTS "supabase_vault" WITH SCHEMA "vault";






CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA "extensions";






CREATE OR REPLACE FUNCTION "public"."get_agent_full_config"("agent_version_uuid" "uuid") RETURNS TABLE("agent_id" "uuid", "agent_name" "text", "version" "text", "display_id" "text", "config" "jsonb")
    LANGUAGE "plpgsql"
    AS $$
BEGIN
    RETURN QUERY
    SELECT 
        av.agent_id,
        av.name,
        av.version,
        av.display_id,
        jsonb_build_object(
            'initial_welcome_message', ac.initial_welcome_message,
            'confirmation_message', ac.confirmation_message,
            'custom_instructions', ac.custom_instructions,
            'support_email', ac.support_email,
            'logo_url', ac.logo_url,
            'icon_url', ac.icon_url,
            'font_family', ac.font_family,
            'default_layout_mode', ac.default_layout_mode,
            'selected_voice', ac.selected_voice,
            'issues_enabled', ac.issues_enabled,
            'resources_enabled', ac.resources_enabled,
            'color_scheme', jsonb_build_object(
                'background', acs.background_color,
                'primary_button', acs.primary_button_color,
                'secondary_button', acs.secondary_button_color,
                'text', acs.text_color
            ),
            'visibility', jsonb_build_object(
                'mode', avs.mode
            ),
            'email_visibility', jsonb_build_object(
                'mode', aev.mode,
                'emails', (
                    SELECT jsonb_agg(email)
                    FROM agent_email_visibility_list aevl
                    WHERE aevl.email_visibility_id = aev.id
                )
            ),
            'resources', jsonb_build_object(
                'community_enabled', ar.community_enabled,
                'platform_enabled', ar.platform_enabled,
                'social_enabled', ar.social_enabled
            )
        ) as config
    FROM agent_versions av
    LEFT JOIN agent_configs ac ON av.id = ac.agent_version_id
    LEFT JOIN agent_color_schemes acs ON ac.id = acs.agent_config_id
    LEFT JOIN agent_visibility_settings avs ON ac.id = avs.agent_config_id
    LEFT JOIN agent_email_visibility aev ON ac.id = aev.agent_config_id
    LEFT JOIN agent_resources ar ON ac.id = ar.agent_config_id
    WHERE av.id = agent_version_uuid;
END;
$$;


ALTER FUNCTION "public"."get_agent_full_config"("agent_version_uuid" "uuid") OWNER TO "postgres";


CREATE OR REPLACE FUNCTION "public"."get_session_recording_full"("session_uuid" "uuid") RETURNS TABLE("session_id" "uuid", "organization_id" "uuid", "display_id" "text", "email" "text", "session_data" "jsonb")
    LANGUAGE "plpgsql"
    AS $$
BEGIN
    RETURN QUERY
    SELECT 
        sr.id,
        sr.organization_id,
        sr.display_id,
        sr.email,
        jsonb_build_object(
            'session_type', sr.session_type,
            'status', sr.status,
            'analysis_status', sr.analysis_status,
            'analysis_timestamp', sr.analysis_timestamp,
            'start_time', sr.start_time,
            'end_time', sr.end_time,
            'watched', sr.watched,
            'transcript', (
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'speaker', speaker,
                        'text', text,
                        'timestamp', timestamp,
                        'has_snapshot', has_snapshot
                    ) ORDER BY sequence_number
                )
                FROM session_transcript_entries
                WHERE session_recording_id = sr.id
            ),
            'insights', (
                SELECT jsonb_build_object(
                    'churn_risk', churn_risk,
                    'conversation_title', conversation_title,
                    'core_objective', core_objective,
                    'effort_score', effort_score,
                    'escalation_recommended', escalation_recommended,
                    'feature_request', feature_request,
                    'key_frustration', key_frustration,
                    'resolution_status', resolution_status,
                    'sentiment_label', sentiment_label,
                    'sentiment_summary', sentiment_summary
                )
                FROM session_insights
                WHERE session_recording_id = sr.id
            ),
            'token_usage', (
                SELECT jsonb_build_object(
                    'prompt_tokens', prompt_tokens,
                    'response_tokens', response_tokens,
                    'cached_content_tokens', cached_content_tokens,
                    'thoughts_tokens', thoughts_tokens,
                    'tool_use_prompt_tokens', tool_use_prompt_tokens,
                    'total_tokens', total_tokens,
                    'last_updated', last_updated
                )
                FROM session_token_usage
                WHERE session_recording_id = sr.id
            ),
            'dom_recording', (
                SELECT jsonb_build_object(
                    'has_dom_recording', has_dom_recording,
                    'dom_event_count', dom_event_count,
                    'dom_recording_duration', dom_recording_duration,
                    'dom_recording_start_time', dom_recording_start_time,
                    'dom_recording_end_time', dom_recording_end_time,
                    'dom_recording_path', dom_recording_path,
                    'dom_recording_size', dom_recording_size,
                    'dom_recording_upload_timestamp', dom_recording_upload_timestamp,
                    'viewport_width', viewport_width,
                    'viewport_height', viewport_height
                )
                FROM dom_recording_metadata
                WHERE session_recording_id = sr.id
            )
        ) as session_data
    FROM session_recordings sr
    WHERE sr.id = session_uuid;
END;
$$;


ALTER FUNCTION "public"."get_session_recording_full"("session_uuid" "uuid") OWNER TO "postgres";


CREATE OR REPLACE FUNCTION "public"."get_user_organizations"("user_uuid" "uuid") RETURNS TABLE("organization_id" "uuid", "organization_name" "text", "company_name" "text", "user_role" "text", "joined_at" timestamp with time zone)
    LANGUAGE "plpgsql"
    AS $$
BEGIN
    RETURN QUERY
    SELECT 
        o.id,
        o.name,
        cp.company_name,
        om.role,
        om.joined_at
    FROM organizations o
    JOIN organization_members om ON o.id = om.organization_id
    LEFT JOIN company_profiles cp ON o.id = cp.organization_id
    WHERE om.user_id = user_uuid
    ORDER BY om.joined_at DESC;
END;
$$;


ALTER FUNCTION "public"."get_user_organizations"("user_uuid" "uuid") OWNER TO "postgres";


CREATE OR REPLACE FUNCTION "public"."update_updated_at_column"() RETURNS "trigger"
    LANGUAGE "plpgsql"
    AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$;


ALTER FUNCTION "public"."update_updated_at_column"() OWNER TO "postgres";

SET default_tablespace = '';

SET default_table_access_method = "heap";


CREATE TABLE IF NOT EXISTS "public"."agent_configs" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "agent_version_id" "uuid",
    "initial_welcome_message" "text",
    "confirmation_message" "text",
    "custom_instructions" "text",
    "support_email" "text",
    "logo_url" "text",
    "icon_url" "text",
    "font_family" "text" DEFAULT 'Inter'::"text",
    "default_layout_mode" "text" DEFAULT 'splitscreen'::"text",
    "selected_voice" "text" DEFAULT 'orus'::"text",
    "issues_enabled" boolean DEFAULT false,
    "resources_enabled" boolean DEFAULT false,
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."agent_configs" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."agent_versions" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "legacy_firestore_id" "text",
    "agent_id" "uuid",
    "version" "text" NOT NULL,
    "display_id" "text" NOT NULL,
    "name" "text",
    "created_at" timestamp with time zone DEFAULT "now"(),
    "updated_at" timestamp with time zone DEFAULT "now"(),
    "updated_by_email" "text",
    "config" "jsonb"
);


ALTER TABLE "public"."agent_versions" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."agents" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "legacy_firestore_id" "text",
    "organization_id" "uuid",
    "created_by_user_id" "uuid",
    "name" "text" NOT NULL,
    "current_prod_version_id" "uuid",
    "latest_prod_version" "text",
    "created_at" timestamp with time zone DEFAULT "now"(),
    "updated_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."agents" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."organizations" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "created_by_user_id" "uuid",
    "legacy_firestore_id" "text",
    "name" "text" NOT NULL,
    "company_url" "text",
    "logo_url" "text",
    "support_email" "text",
    "platform_resources" "jsonb",
    "created_at" timestamp with time zone DEFAULT "now"(),
    "updated_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."organizations" OWNER TO "postgres";


CREATE OR REPLACE VIEW "public"."active_agents_view" WITH ("security_invoker"='on') AS
 SELECT "a"."id",
    "a"."name",
    "a"."organization_id",
    "o"."name" AS "organization_name",
    "av"."version",
    "av"."display_id",
    "ac"."initial_welcome_message",
    "ac"."logo_url",
    "a"."created_at",
    "a"."updated_at"
   FROM ((("public"."agents" "a"
     JOIN "public"."organizations" "o" ON (("a"."organization_id" = "o"."id")))
     LEFT JOIN "public"."agent_versions" "av" ON (("a"."current_prod_version_id" = "av"."id")))
     LEFT JOIN "public"."agent_configs" "ac" ON (("av"."id" = "ac"."agent_version_id")));


ALTER VIEW "public"."active_agents_view" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."agent_color_schemes" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "agent_config_id" "uuid",
    "background_color" "text" DEFAULT '#ffffff'::"text",
    "primary_button_color" "text" DEFAULT '#007bff'::"text",
    "secondary_button_color" "text" DEFAULT '#007bff'::"text",
    "text_color" "text",
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."agent_color_schemes" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."agent_email_visibility" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "agent_config_id" "uuid",
    "mode" "text" DEFAULT 'off'::"text",
    "created_at" timestamp with time zone DEFAULT "now"(),
    CONSTRAINT "agent_email_visibility_mode_check" CHECK (("mode" = ANY (ARRAY['off'::"text", 'on'::"text", 'conditional'::"text"])))
);


ALTER TABLE "public"."agent_email_visibility" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."agent_email_visibility_list" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "email_visibility_id" "uuid",
    "email" "text" NOT NULL,
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."agent_email_visibility_list" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."agent_resources" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "agent_config_id" "uuid",
    "community_enabled" boolean DEFAULT false,
    "platform_enabled" boolean DEFAULT false,
    "social_enabled" boolean DEFAULT false,
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."agent_resources" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."agent_version_knowledge_sources" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "agent_version_id" "uuid",
    "knowledge_source_id" "uuid",
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."agent_version_knowledge_sources" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."agent_version_walkthroughs" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "agent_version_id" "uuid",
    "walkthrough_id" "uuid",
    "display_order" integer NOT NULL,
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."agent_version_walkthroughs" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."agent_visibility_settings" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "agent_config_id" "uuid",
    "mode" "text" DEFAULT 'off'::"text",
    "created_at" timestamp with time zone DEFAULT "now"(),
    CONSTRAINT "agent_visibility_settings_mode_check" CHECK (("mode" = ANY (ARRAY['off'::"text", 'on'::"text", 'conditional'::"text"])))
);


ALTER TABLE "public"."agent_visibility_settings" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."company_key_features" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "company_profile_id" "uuid",
    "feature_text" "text" NOT NULL,
    "display_order" integer NOT NULL,
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."company_key_features" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."company_profiles" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "organization_id" "uuid",
    "company_name" "text" NOT NULL,
    "product" "text",
    "summary" "text",
    "tone_guide" "text",
    "help_center_url" "text",
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."company_profiles" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."dom_recording_metadata" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "session_recording_id" "uuid",
    "has_dom_recording" boolean DEFAULT false,
    "dom_event_count" integer,
    "dom_recording_duration" integer,
    "dom_recording_start_time" bigint,
    "dom_recording_end_time" bigint,
    "dom_recording_path" "text",
    "dom_recording_size" integer,
    "dom_recording_upload_timestamp" timestamp with time zone,
    "viewport_width" integer,
    "viewport_height" integer,
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."dom_recording_metadata" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."hyperspell_credentials" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "organization_id" "uuid",
    "user_token" "text",
    "token_expires_at" timestamp with time zone,
    "created_at" timestamp with time zone DEFAULT "now"(),
    "updated_at" timestamp with time zone DEFAULT "now"(),
    "weights" "jsonb"
);


ALTER TABLE "public"."hyperspell_credentials" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."knowledge_source_crawler_metadata" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "knowledge_source_id" "uuid",
    "last_crawler_status_check_at" timestamp with time zone,
    "last_crawler_submission_at" timestamp with time zone,
    "created_at" timestamp with time zone DEFAULT "now"(),
    "updated_at_firestore" timestamp with time zone
);


ALTER TABLE "public"."knowledge_source_crawler_metadata" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."knowledge_sources" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "legacy_firestore_id" "text",
    "organization_id" "uuid",
    "created_by_user_id" "uuid",
    "name" "text" NOT NULL,
    "source_url" "text",
    "type" "text",
    "status" "text",
    "ui_status" "text",
    "crawler_service" "text",
    "crawler_session_id" "text",
    "last_successfully_synced_at" timestamp with time zone,
    "created_at" timestamp with time zone DEFAULT "now"(),
    "updated_at" timestamp with time zone DEFAULT "now"(),
    "weight" real DEFAULT '1'::real
);


ALTER TABLE "public"."knowledge_sources" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."organization_invitations" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "organization_id" "uuid",
    "email" "text" NOT NULL,
    "role" "text" NOT NULL,
    "status" "text" DEFAULT 'pending'::"text",
    "invited_by" "uuid",
    "invited_at" timestamp with time zone DEFAULT "now"(),
    "expires_at" timestamp with time zone,
    "accepted_at" timestamp with time zone,
    "token" "text",
    CONSTRAINT "organization_invitations_role_check" CHECK (("role" = ANY (ARRAY['admin'::"text", 'owner'::"text", 'member'::"text", 'viewer'::"text"])))
);


ALTER TABLE "public"."organization_invitations" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."organization_members" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "organization_id" "uuid",
    "user_id" "uuid",
    "role" "text" NOT NULL,
    "joined_at" timestamp with time zone DEFAULT "now"(),
    "created_at" timestamp with time zone DEFAULT "now"(),
    CONSTRAINT "organization_members_role_check" CHECK (("role" = ANY (ARRAY['admin'::"text", 'owner'::"text", 'member'::"text", 'viewer'::"text"])))
);


ALTER TABLE "public"."organization_members" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."organization_scraped_urls" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "scraping_metadata_id" "uuid",
    "url" "text" NOT NULL,
    "display_order" integer,
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."organization_scraped_urls" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."organization_scraping_metadata" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "organization_id" "uuid",
    "scraped_at" timestamp with time zone,
    "total_pages_scraped" integer,
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."organization_scraping_metadata" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."pages" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "knowledge_source_id" "uuid" NOT NULL,
    "url" "text" NOT NULL,
    "title" "text",
    "content" "text",
    "created_at" timestamp with time zone DEFAULT "now"(),
    "updated_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."pages" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."processing_errors" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "error_type" "text" NOT NULL,
    "error_message" "text" NOT NULL,
    "stack_trace" "text",
    "context" "text",
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."processing_errors" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."session_insights" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "session_recording_id" "uuid",
    "churn_risk" "text",
    "conversation_title" "text",
    "core_objective" "text",
    "effort_score" integer,
    "escalation_recommended" boolean DEFAULT false,
    "feature_request" "text",
    "key_frustration" "text",
    "resolution_status" "text",
    "sentiment_label" "text",
    "sentiment_summary" "text",
    "created_at" timestamp with time zone DEFAULT "now"(),
    CONSTRAINT "session_insights_churn_risk_check" CHECK (("churn_risk" = ANY (ARRAY['Low'::"text", 'Medium'::"text", 'High'::"text"]))),
    CONSTRAINT "session_insights_effort_score_check" CHECK ((("effort_score" >= 1) AND ("effort_score" <= 5)))
);


ALTER TABLE "public"."session_insights" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."session_recordings" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "created_by_user_id" "text",
    "legacy_firestore_id" "text",
    "organization_id" "uuid",
    "display_id" "text",
    "email" "text",
    "session_type" "text",
    "status" "text",
    "analysis_status" "text",
    "analysis_timestamp" timestamp with time zone,
    "start_time" timestamp with time zone,
    "end_time" timestamp with time zone,
    "watched" boolean DEFAULT false,
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."session_recordings" OWNER TO "postgres";


CREATE OR REPLACE VIEW "public"."session_recordings_with_insights" WITH ("security_invoker"='on') AS
 SELECT "sr"."id",
    "sr"."organization_id",
    "sr"."display_id",
    "sr"."email",
    "sr"."session_type",
    "sr"."status",
    "sr"."analysis_status",
    "sr"."start_time",
    "sr"."end_time",
    "si"."churn_risk",
    "si"."sentiment_label",
    "si"."resolution_status",
    "si"."escalation_recommended",
    "sr"."created_at"
   FROM ("public"."session_recordings" "sr"
     LEFT JOIN "public"."session_insights" "si" ON (("sr"."id" = "si"."session_recording_id")));


ALTER VIEW "public"."session_recordings_with_insights" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."session_token_usage" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "session_recording_id" "uuid",
    "prompt_tokens" integer DEFAULT 0,
    "response_tokens" integer DEFAULT 0,
    "cached_content_tokens" integer DEFAULT 0,
    "thoughts_tokens" integer DEFAULT 0,
    "tool_use_prompt_tokens" integer DEFAULT 0,
    "total_tokens" integer DEFAULT 0,
    "last_updated" timestamp with time zone,
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."session_token_usage" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."session_transcript_entries" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "session_recording_id" "uuid",
    "speaker" "text" NOT NULL,
    "text" "text" NOT NULL,
    "timestamp" timestamp with time zone NOT NULL,
    "has_snapshot" boolean DEFAULT false,
    "sequence_number" integer NOT NULL,
    "created_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."session_transcript_entries" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."users" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "firebase_uid" "text",
    "email" "text" NOT NULL,
    "display_name" "text",
    "photo_url" "text",
    "timezone" "text" DEFAULT 'America/New_York'::"text",
    "created_at" timestamp with time zone DEFAULT "now"(),
    "updated_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."users" OWNER TO "postgres";


CREATE TABLE IF NOT EXISTS "public"."walkthroughs" (
    "id" "uuid" DEFAULT "gen_random_uuid"() NOT NULL,
    "legacy_firestore_id" "text" NOT NULL,
    "organization_id" "uuid",
    "created_by_user_id" "uuid",
    "title" "text" NOT NULL,
    "description" "text",
    "context" "text",
    "file_name" "text",
    "video_url" "text",
    "video_storage_path" "text",
    "status" "text",
    "created_at" timestamp with time zone DEFAULT "now"(),
    "updated_at" timestamp with time zone DEFAULT "now"()
);


ALTER TABLE "public"."walkthroughs" OWNER TO "postgres";


ALTER TABLE ONLY "public"."agent_color_schemes"
    ADD CONSTRAINT "agent_color_schemes_agent_config_id_key" UNIQUE ("agent_config_id");



ALTER TABLE ONLY "public"."agent_color_schemes"
    ADD CONSTRAINT "agent_color_schemes_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."agent_configs"
    ADD CONSTRAINT "agent_configs_agent_version_id_key" UNIQUE ("agent_version_id");



ALTER TABLE ONLY "public"."agent_configs"
    ADD CONSTRAINT "agent_configs_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."agent_email_visibility"
    ADD CONSTRAINT "agent_email_visibility_agent_config_id_key" UNIQUE ("agent_config_id");



ALTER TABLE ONLY "public"."agent_email_visibility_list"
    ADD CONSTRAINT "agent_email_visibility_list_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."agent_email_visibility"
    ADD CONSTRAINT "agent_email_visibility_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."agent_resources"
    ADD CONSTRAINT "agent_resources_agent_config_id_key" UNIQUE ("agent_config_id");



ALTER TABLE ONLY "public"."agent_resources"
    ADD CONSTRAINT "agent_resources_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."agent_version_knowledge_sources"
    ADD CONSTRAINT "agent_version_knowledge_sourc_agent_version_id_knowledge_so_key" UNIQUE ("agent_version_id", "knowledge_source_id");



ALTER TABLE ONLY "public"."agent_version_knowledge_sources"
    ADD CONSTRAINT "agent_version_knowledge_sources_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."agent_version_walkthroughs"
    ADD CONSTRAINT "agent_version_walkthroughs_agent_version_id_walkthrough_id_key" UNIQUE ("agent_version_id", "walkthrough_id");



ALTER TABLE ONLY "public"."agent_version_walkthroughs"
    ADD CONSTRAINT "agent_version_walkthroughs_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."agent_versions"
    ADD CONSTRAINT "agent_versions_agent_id_version_key" UNIQUE ("agent_id", "version");



ALTER TABLE ONLY "public"."agent_versions"
    ADD CONSTRAINT "agent_versions_display_id_key" UNIQUE ("display_id");



ALTER TABLE ONLY "public"."agent_versions"
    ADD CONSTRAINT "agent_versions_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."agent_visibility_settings"
    ADD CONSTRAINT "agent_visibility_settings_agent_config_id_key" UNIQUE ("agent_config_id");



ALTER TABLE ONLY "public"."agent_visibility_settings"
    ADD CONSTRAINT "agent_visibility_settings_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."agents"
    ADD CONSTRAINT "agents_legacy_firestore_id_key" UNIQUE ("legacy_firestore_id");



ALTER TABLE ONLY "public"."agents"
    ADD CONSTRAINT "agents_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."company_key_features"
    ADD CONSTRAINT "company_key_features_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."company_profiles"
    ADD CONSTRAINT "company_profiles_organization_id_key" UNIQUE ("organization_id");



ALTER TABLE ONLY "public"."company_profiles"
    ADD CONSTRAINT "company_profiles_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."dom_recording_metadata"
    ADD CONSTRAINT "dom_recording_metadata_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."dom_recording_metadata"
    ADD CONSTRAINT "dom_recording_metadata_session_recording_id_key" UNIQUE ("session_recording_id");



ALTER TABLE ONLY "public"."hyperspell_credentials"
    ADD CONSTRAINT "hyperspell_credentials_organization_id_key" UNIQUE ("organization_id");



ALTER TABLE ONLY "public"."hyperspell_credentials"
    ADD CONSTRAINT "hyperspell_credentials_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."knowledge_source_crawler_metadata"
    ADD CONSTRAINT "knowledge_source_crawler_metadata_knowledge_source_id_key" UNIQUE ("knowledge_source_id");



ALTER TABLE ONLY "public"."knowledge_source_crawler_metadata"
    ADD CONSTRAINT "knowledge_source_crawler_metadata_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."knowledge_sources"
    ADD CONSTRAINT "knowledge_sources_legacy_firestore_id_key" UNIQUE ("legacy_firestore_id");



ALTER TABLE ONLY "public"."knowledge_sources"
    ADD CONSTRAINT "knowledge_sources_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."organization_invitations"
    ADD CONSTRAINT "organization_invitations_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."organization_members"
    ADD CONSTRAINT "organization_members_organization_id_user_id_key" UNIQUE ("organization_id", "user_id");



ALTER TABLE ONLY "public"."organization_members"
    ADD CONSTRAINT "organization_members_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."organization_scraped_urls"
    ADD CONSTRAINT "organization_scraped_urls_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."organization_scraping_metadata"
    ADD CONSTRAINT "organization_scraping_metadata_organization_id_key" UNIQUE ("organization_id");



ALTER TABLE ONLY "public"."organization_scraping_metadata"
    ADD CONSTRAINT "organization_scraping_metadata_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."organizations"
    ADD CONSTRAINT "organizations_legacy_firestore_id_key" UNIQUE ("legacy_firestore_id");



ALTER TABLE ONLY "public"."organizations"
    ADD CONSTRAINT "organizations_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."pages"
    ADD CONSTRAINT "pages_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."processing_errors"
    ADD CONSTRAINT "processing_errors_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."session_insights"
    ADD CONSTRAINT "session_insights_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."session_insights"
    ADD CONSTRAINT "session_insights_session_recording_id_key" UNIQUE ("session_recording_id");



ALTER TABLE ONLY "public"."session_recordings"
    ADD CONSTRAINT "session_recordings_legacy_firestore_id_key" UNIQUE ("legacy_firestore_id");



ALTER TABLE ONLY "public"."session_recordings"
    ADD CONSTRAINT "session_recordings_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."session_token_usage"
    ADD CONSTRAINT "session_token_usage_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."session_token_usage"
    ADD CONSTRAINT "session_token_usage_session_recording_id_key" UNIQUE ("session_recording_id");



ALTER TABLE ONLY "public"."session_transcript_entries"
    ADD CONSTRAINT "session_transcript_entries_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."users"
    ADD CONSTRAINT "users_email_key" UNIQUE ("email");



ALTER TABLE ONLY "public"."users"
    ADD CONSTRAINT "users_pkey" PRIMARY KEY ("id");



ALTER TABLE ONLY "public"."walkthroughs"
    ADD CONSTRAINT "walkthroughs_legacy_firestore_id_key" UNIQUE ("legacy_firestore_id");



ALTER TABLE ONLY "public"."walkthroughs"
    ADD CONSTRAINT "walkthroughs_pkey" PRIMARY KEY ("id");



CREATE INDEX "idx_agent_versions_agent" ON "public"."agent_versions" USING "btree" ("agent_id");



CREATE INDEX "idx_agent_versions_display_id" ON "public"."agent_versions" USING "btree" ("display_id");



CREATE INDEX "idx_agent_versions_legacy_id" ON "public"."agent_versions" USING "btree" ("legacy_firestore_id");



CREATE INDEX "idx_agents_created" ON "public"."agents" USING "btree" ("created_at" DESC);



CREATE INDEX "idx_agents_created_by" ON "public"."agents" USING "btree" ("created_by_user_id");



CREATE INDEX "idx_agents_legacy_id" ON "public"."agents" USING "btree" ("legacy_firestore_id");



CREATE INDEX "idx_agents_org" ON "public"."agents" USING "btree" ("organization_id");



CREATE INDEX "idx_knowledge_sources_legacy_id" ON "public"."knowledge_sources" USING "btree" ("legacy_firestore_id");



CREATE INDEX "idx_knowledge_sources_name_search" ON "public"."knowledge_sources" USING "gin" ("to_tsvector"('"english"'::"regconfig", "name"));



CREATE INDEX "idx_knowledge_sources_org" ON "public"."knowledge_sources" USING "btree" ("organization_id");



CREATE INDEX "idx_knowledge_sources_status" ON "public"."knowledge_sources" USING "btree" ("status");



CREATE INDEX "idx_knowledge_sources_type" ON "public"."knowledge_sources" USING "btree" ("type");



CREATE INDEX "idx_org_created" ON "public"."organizations" USING "btree" ("created_at" DESC);



CREATE INDEX "idx_org_legacy_id" ON "public"."organizations" USING "btree" ("legacy_firestore_id");



CREATE INDEX "idx_org_members_org" ON "public"."organization_members" USING "btree" ("organization_id");



CREATE INDEX "idx_org_members_role" ON "public"."organization_members" USING "btree" ("role");



CREATE INDEX "idx_org_members_user" ON "public"."organization_members" USING "btree" ("user_id");



CREATE INDEX "idx_org_name" ON "public"."organizations" USING "btree" ("name");



CREATE INDEX "idx_session_recordings_created" ON "public"."session_recordings" USING "btree" ("created_at" DESC);



CREATE INDEX "idx_session_recordings_display_id" ON "public"."session_recordings" USING "btree" ("display_id");



CREATE INDEX "idx_session_recordings_email" ON "public"."session_recordings" USING "btree" ("email");



CREATE INDEX "idx_session_recordings_legacy_id" ON "public"."session_recordings" USING "btree" ("legacy_firestore_id");



CREATE INDEX "idx_session_recordings_org" ON "public"."session_recordings" USING "btree" ("organization_id");



CREATE INDEX "idx_session_recordings_status" ON "public"."session_recordings" USING "btree" ("status");



CREATE INDEX "idx_transcript_sequence" ON "public"."session_transcript_entries" USING "btree" ("session_recording_id", "sequence_number");



CREATE INDEX "idx_transcript_session" ON "public"."session_transcript_entries" USING "btree" ("session_recording_id");



CREATE INDEX "idx_transcript_text_search" ON "public"."session_transcript_entries" USING "gin" ("to_tsvector"('"english"'::"regconfig", "text"));



CREATE INDEX "idx_users_email" ON "public"."users" USING "btree" ("email");



CREATE INDEX "idx_users_firebase_uid" ON "public"."users" USING "btree" ("firebase_uid");



CREATE INDEX "idx_walkthroughs_context_search" ON "public"."walkthroughs" USING "gin" ("to_tsvector"('"english"'::"regconfig", "context"));



CREATE INDEX "idx_walkthroughs_created" ON "public"."walkthroughs" USING "btree" ("created_at" DESC);



CREATE INDEX "idx_walkthroughs_legacy_id" ON "public"."walkthroughs" USING "btree" ("legacy_firestore_id");



CREATE INDEX "idx_walkthroughs_org" ON "public"."walkthroughs" USING "btree" ("organization_id");



CREATE INDEX "idx_walkthroughs_status" ON "public"."walkthroughs" USING "btree" ("status");



CREATE OR REPLACE TRIGGER "update_agent_versions_updated_at" BEFORE UPDATE ON "public"."agent_versions" FOR EACH ROW EXECUTE FUNCTION "public"."update_updated_at_column"();



CREATE OR REPLACE TRIGGER "update_agents_updated_at" BEFORE UPDATE ON "public"."agents" FOR EACH ROW EXECUTE FUNCTION "public"."update_updated_at_column"();



CREATE OR REPLACE TRIGGER "update_hyperspell_credentials_updated_at" BEFORE UPDATE ON "public"."hyperspell_credentials" FOR EACH ROW EXECUTE FUNCTION "public"."update_updated_at_column"();



CREATE OR REPLACE TRIGGER "update_knowledge_sources_updated_at" BEFORE UPDATE ON "public"."knowledge_sources" FOR EACH ROW EXECUTE FUNCTION "public"."update_updated_at_column"();



CREATE OR REPLACE TRIGGER "update_organizations_updated_at" BEFORE UPDATE ON "public"."organizations" FOR EACH ROW EXECUTE FUNCTION "public"."update_updated_at_column"();



CREATE OR REPLACE TRIGGER "update_users_updated_at" BEFORE UPDATE ON "public"."users" FOR EACH ROW EXECUTE FUNCTION "public"."update_updated_at_column"();



CREATE OR REPLACE TRIGGER "update_walkthroughs_updated_at" BEFORE UPDATE ON "public"."walkthroughs" FOR EACH ROW EXECUTE FUNCTION "public"."update_updated_at_column"();



ALTER TABLE ONLY "public"."agent_color_schemes"
    ADD CONSTRAINT "agent_color_schemes_agent_config_id_fkey" FOREIGN KEY ("agent_config_id") REFERENCES "public"."agent_configs"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."agent_configs"
    ADD CONSTRAINT "agent_configs_agent_version_id_fkey" FOREIGN KEY ("agent_version_id") REFERENCES "public"."agent_versions"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."agent_email_visibility"
    ADD CONSTRAINT "agent_email_visibility_agent_config_id_fkey" FOREIGN KEY ("agent_config_id") REFERENCES "public"."agent_configs"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."agent_email_visibility_list"
    ADD CONSTRAINT "agent_email_visibility_list_email_visibility_id_fkey" FOREIGN KEY ("email_visibility_id") REFERENCES "public"."agent_email_visibility"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."agent_resources"
    ADD CONSTRAINT "agent_resources_agent_config_id_fkey" FOREIGN KEY ("agent_config_id") REFERENCES "public"."agent_configs"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."agent_version_knowledge_sources"
    ADD CONSTRAINT "agent_version_knowledge_sources_agent_version_id_fkey" FOREIGN KEY ("agent_version_id") REFERENCES "public"."agent_versions"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."agent_version_knowledge_sources"
    ADD CONSTRAINT "agent_version_knowledge_sources_knowledge_source_id_fkey" FOREIGN KEY ("knowledge_source_id") REFERENCES "public"."knowledge_sources"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."agent_version_walkthroughs"
    ADD CONSTRAINT "agent_version_walkthroughs_agent_version_id_fkey" FOREIGN KEY ("agent_version_id") REFERENCES "public"."agent_versions"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."agent_version_walkthroughs"
    ADD CONSTRAINT "agent_version_walkthroughs_walkthrough_id_fkey" FOREIGN KEY ("walkthrough_id") REFERENCES "public"."walkthroughs"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."agent_versions"
    ADD CONSTRAINT "agent_versions_agent_id_fkey" FOREIGN KEY ("agent_id") REFERENCES "public"."agents"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."agent_visibility_settings"
    ADD CONSTRAINT "agent_visibility_settings_agent_config_id_fkey" FOREIGN KEY ("agent_config_id") REFERENCES "public"."agent_configs"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."agents"
    ADD CONSTRAINT "agents_created_by_user_id_fkey" FOREIGN KEY ("created_by_user_id") REFERENCES "public"."users"("id");



ALTER TABLE ONLY "public"."agents"
    ADD CONSTRAINT "agents_organization_id_fkey" FOREIGN KEY ("organization_id") REFERENCES "public"."organizations"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."company_key_features"
    ADD CONSTRAINT "company_key_features_company_profile_id_fkey" FOREIGN KEY ("company_profile_id") REFERENCES "public"."company_profiles"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."company_profiles"
    ADD CONSTRAINT "company_profiles_organization_id_fkey" FOREIGN KEY ("organization_id") REFERENCES "public"."organizations"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."dom_recording_metadata"
    ADD CONSTRAINT "dom_recording_metadata_session_recording_id_fkey" FOREIGN KEY ("session_recording_id") REFERENCES "public"."session_recordings"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."hyperspell_credentials"
    ADD CONSTRAINT "hyperspell_credentials_organization_id_fkey" FOREIGN KEY ("organization_id") REFERENCES "public"."organizations"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."knowledge_source_crawler_metadata"
    ADD CONSTRAINT "knowledge_source_crawler_metadata_knowledge_source_id_fkey" FOREIGN KEY ("knowledge_source_id") REFERENCES "public"."knowledge_sources"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."knowledge_sources"
    ADD CONSTRAINT "knowledge_sources_created_by_user_id_fkey" FOREIGN KEY ("created_by_user_id") REFERENCES "public"."users"("id");



ALTER TABLE ONLY "public"."knowledge_sources"
    ADD CONSTRAINT "knowledge_sources_organization_id_fkey" FOREIGN KEY ("organization_id") REFERENCES "public"."organizations"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."organization_invitations"
    ADD CONSTRAINT "organization_invitations_invited_by_fkey" FOREIGN KEY ("invited_by") REFERENCES "public"."users"("id");



ALTER TABLE ONLY "public"."organization_invitations"
    ADD CONSTRAINT "organization_invitations_organization_id_fkey" FOREIGN KEY ("organization_id") REFERENCES "public"."organizations"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."organization_members"
    ADD CONSTRAINT "organization_members_organization_id_fkey" FOREIGN KEY ("organization_id") REFERENCES "public"."organizations"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."organization_members"
    ADD CONSTRAINT "organization_members_user_id_fkey" FOREIGN KEY ("user_id") REFERENCES "public"."users"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."organization_scraped_urls"
    ADD CONSTRAINT "organization_scraped_urls_scraping_metadata_id_fkey" FOREIGN KEY ("scraping_metadata_id") REFERENCES "public"."organization_scraping_metadata"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."organization_scraping_metadata"
    ADD CONSTRAINT "organization_scraping_metadata_organization_id_fkey" FOREIGN KEY ("organization_id") REFERENCES "public"."organizations"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."organizations"
    ADD CONSTRAINT "organizations_created_by_user_id_fkey" FOREIGN KEY ("created_by_user_id") REFERENCES "public"."users"("id");



ALTER TABLE ONLY "public"."session_insights"
    ADD CONSTRAINT "session_insights_session_recording_id_fkey" FOREIGN KEY ("session_recording_id") REFERENCES "public"."session_recordings"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."session_recordings"
    ADD CONSTRAINT "session_recordings_organization_id_fkey" FOREIGN KEY ("organization_id") REFERENCES "public"."organizations"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."session_token_usage"
    ADD CONSTRAINT "session_token_usage_session_recording_id_fkey" FOREIGN KEY ("session_recording_id") REFERENCES "public"."session_recordings"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."session_transcript_entries"
    ADD CONSTRAINT "session_transcript_entries_session_recording_id_fkey" FOREIGN KEY ("session_recording_id") REFERENCES "public"."session_recordings"("id") ON DELETE CASCADE;



ALTER TABLE ONLY "public"."walkthroughs"
    ADD CONSTRAINT "walkthroughs_created_by_user_id_fkey" FOREIGN KEY ("created_by_user_id") REFERENCES "public"."users"("id");



ALTER TABLE ONLY "public"."walkthroughs"
    ADD CONSTRAINT "walkthroughs_organization_id_fkey" FOREIGN KEY ("organization_id") REFERENCES "public"."organizations"("id") ON DELETE CASCADE;



CREATE POLICY "Admins can delete their organizations" ON "public"."organizations" FOR DELETE USING (("id" IN ( SELECT "organization_members"."organization_id"
   FROM "public"."organization_members"
  WHERE (("organization_members"."user_id" = "auth"."uid"()) AND ("organization_members"."role" = 'admin'::"text")))));



CREATE POLICY "Admins can update their organizations" ON "public"."organizations" FOR UPDATE USING (("id" IN ( SELECT "organization_members"."organization_id"
   FROM "public"."organization_members"
  WHERE (("organization_members"."user_id" = "auth"."uid"()) AND ("organization_members"."role" = 'admin'::"text")))));



CREATE POLICY "Members can create agents in their organizations" ON "public"."agents" FOR INSERT WITH CHECK (("organization_id" IN ( SELECT "organization_members"."organization_id"
   FROM "public"."organization_members"
  WHERE (("organization_members"."user_id" = "auth"."uid"()) AND ("organization_members"."role" = ANY (ARRAY['admin'::"text", 'member'::"text"]))))));



CREATE POLICY "Members can create walkthroughs in their organizations" ON "public"."walkthroughs" FOR INSERT WITH CHECK (("organization_id" IN ( SELECT "organization_members"."organization_id"
   FROM "public"."organization_members"
  WHERE (("organization_members"."user_id" = "auth"."uid"()) AND ("organization_members"."role" = ANY (ARRAY['admin'::"text", 'member'::"text"]))))));



CREATE POLICY "Members can update agents in their organizations" ON "public"."agents" FOR UPDATE USING (("organization_id" IN ( SELECT "organization_members"."organization_id"
   FROM "public"."organization_members"
  WHERE (("organization_members"."user_id" = "auth"."uid"()) AND ("organization_members"."role" = ANY (ARRAY['admin'::"text", 'member'::"text"]))))));



CREATE POLICY "Users can view agents in their organizations" ON "public"."agents" FOR SELECT USING (("organization_id" IN ( SELECT "organization_members"."organization_id"
   FROM "public"."organization_members"
  WHERE ("organization_members"."user_id" = "auth"."uid"()))));



CREATE POLICY "Users can view session recordings in their organizations" ON "public"."session_recordings" FOR SELECT USING (("organization_id" IN ( SELECT "organization_members"."organization_id"
   FROM "public"."organization_members"
  WHERE ("organization_members"."user_id" = "auth"."uid"()))));



CREATE POLICY "Users can view their organizations" ON "public"."organizations" FOR SELECT USING (("id" IN ( SELECT "organization_members"."organization_id"
   FROM "public"."organization_members"
  WHERE ("organization_members"."user_id" = "auth"."uid"()))));



CREATE POLICY "Users can view walkthroughs in their organizations" ON "public"."walkthroughs" FOR SELECT USING (("organization_id" IN ( SELECT "organization_members"."organization_id"
   FROM "public"."organization_members"
  WHERE ("organization_members"."user_id" = "auth"."uid"()))));



ALTER TABLE "public"."agent_color_schemes" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."agent_configs" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."agent_email_visibility" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."agent_email_visibility_list" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."agent_resources" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."agent_version_knowledge_sources" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."agent_version_walkthroughs" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."agent_versions" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."agent_visibility_settings" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."agents" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."company_key_features" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."company_profiles" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."dom_recording_metadata" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."hyperspell_credentials" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."knowledge_source_crawler_metadata" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."knowledge_sources" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."organization_invitations" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."organization_members" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."organization_scraped_urls" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."organization_scraping_metadata" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."organizations" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."pages" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."processing_errors" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."session_insights" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."session_recordings" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."session_token_usage" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."session_transcript_entries" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."users" ENABLE ROW LEVEL SECURITY;


ALTER TABLE "public"."walkthroughs" ENABLE ROW LEVEL SECURITY;




ALTER PUBLICATION "supabase_realtime" OWNER TO "postgres";


GRANT USAGE ON SCHEMA "public" TO "postgres";
GRANT USAGE ON SCHEMA "public" TO "anon";
GRANT USAGE ON SCHEMA "public" TO "authenticated";
GRANT USAGE ON SCHEMA "public" TO "service_role";

























































































































































GRANT ALL ON FUNCTION "public"."get_agent_full_config"("agent_version_uuid" "uuid") TO "anon";
GRANT ALL ON FUNCTION "public"."get_agent_full_config"("agent_version_uuid" "uuid") TO "authenticated";
GRANT ALL ON FUNCTION "public"."get_agent_full_config"("agent_version_uuid" "uuid") TO "service_role";



GRANT ALL ON FUNCTION "public"."get_session_recording_full"("session_uuid" "uuid") TO "anon";
GRANT ALL ON FUNCTION "public"."get_session_recording_full"("session_uuid" "uuid") TO "authenticated";
GRANT ALL ON FUNCTION "public"."get_session_recording_full"("session_uuid" "uuid") TO "service_role";



GRANT ALL ON FUNCTION "public"."get_user_organizations"("user_uuid" "uuid") TO "anon";
GRANT ALL ON FUNCTION "public"."get_user_organizations"("user_uuid" "uuid") TO "authenticated";
GRANT ALL ON FUNCTION "public"."get_user_organizations"("user_uuid" "uuid") TO "service_role";



GRANT ALL ON FUNCTION "public"."update_updated_at_column"() TO "anon";
GRANT ALL ON FUNCTION "public"."update_updated_at_column"() TO "authenticated";
GRANT ALL ON FUNCTION "public"."update_updated_at_column"() TO "service_role";


















GRANT ALL ON TABLE "public"."agent_configs" TO "anon";
GRANT ALL ON TABLE "public"."agent_configs" TO "authenticated";
GRANT ALL ON TABLE "public"."agent_configs" TO "service_role";



GRANT ALL ON TABLE "public"."agent_versions" TO "anon";
GRANT ALL ON TABLE "public"."agent_versions" TO "authenticated";
GRANT ALL ON TABLE "public"."agent_versions" TO "service_role";



GRANT ALL ON TABLE "public"."agents" TO "anon";
GRANT ALL ON TABLE "public"."agents" TO "authenticated";
GRANT ALL ON TABLE "public"."agents" TO "service_role";



GRANT ALL ON TABLE "public"."organizations" TO "anon";
GRANT ALL ON TABLE "public"."organizations" TO "authenticated";
GRANT ALL ON TABLE "public"."organizations" TO "service_role";



GRANT ALL ON TABLE "public"."active_agents_view" TO "anon";
GRANT ALL ON TABLE "public"."active_agents_view" TO "authenticated";
GRANT ALL ON TABLE "public"."active_agents_view" TO "service_role";



GRANT ALL ON TABLE "public"."agent_color_schemes" TO "anon";
GRANT ALL ON TABLE "public"."agent_color_schemes" TO "authenticated";
GRANT ALL ON TABLE "public"."agent_color_schemes" TO "service_role";



GRANT ALL ON TABLE "public"."agent_email_visibility" TO "anon";
GRANT ALL ON TABLE "public"."agent_email_visibility" TO "authenticated";
GRANT ALL ON TABLE "public"."agent_email_visibility" TO "service_role";



GRANT ALL ON TABLE "public"."agent_email_visibility_list" TO "anon";
GRANT ALL ON TABLE "public"."agent_email_visibility_list" TO "authenticated";
GRANT ALL ON TABLE "public"."agent_email_visibility_list" TO "service_role";



GRANT ALL ON TABLE "public"."agent_resources" TO "anon";
GRANT ALL ON TABLE "public"."agent_resources" TO "authenticated";
GRANT ALL ON TABLE "public"."agent_resources" TO "service_role";



GRANT ALL ON TABLE "public"."agent_version_knowledge_sources" TO "anon";
GRANT ALL ON TABLE "public"."agent_version_knowledge_sources" TO "authenticated";
GRANT ALL ON TABLE "public"."agent_version_knowledge_sources" TO "service_role";



GRANT ALL ON TABLE "public"."agent_version_walkthroughs" TO "anon";
GRANT ALL ON TABLE "public"."agent_version_walkthroughs" TO "authenticated";
GRANT ALL ON TABLE "public"."agent_version_walkthroughs" TO "service_role";



GRANT ALL ON TABLE "public"."agent_visibility_settings" TO "anon";
GRANT ALL ON TABLE "public"."agent_visibility_settings" TO "authenticated";
GRANT ALL ON TABLE "public"."agent_visibility_settings" TO "service_role";



GRANT ALL ON TABLE "public"."company_key_features" TO "anon";
GRANT ALL ON TABLE "public"."company_key_features" TO "authenticated";
GRANT ALL ON TABLE "public"."company_key_features" TO "service_role";



GRANT ALL ON TABLE "public"."company_profiles" TO "anon";
GRANT ALL ON TABLE "public"."company_profiles" TO "authenticated";
GRANT ALL ON TABLE "public"."company_profiles" TO "service_role";



GRANT ALL ON TABLE "public"."dom_recording_metadata" TO "anon";
GRANT ALL ON TABLE "public"."dom_recording_metadata" TO "authenticated";
GRANT ALL ON TABLE "public"."dom_recording_metadata" TO "service_role";



GRANT ALL ON TABLE "public"."hyperspell_credentials" TO "anon";
GRANT ALL ON TABLE "public"."hyperspell_credentials" TO "authenticated";
GRANT ALL ON TABLE "public"."hyperspell_credentials" TO "service_role";



GRANT ALL ON TABLE "public"."knowledge_source_crawler_metadata" TO "anon";
GRANT ALL ON TABLE "public"."knowledge_source_crawler_metadata" TO "authenticated";
GRANT ALL ON TABLE "public"."knowledge_source_crawler_metadata" TO "service_role";



GRANT ALL ON TABLE "public"."knowledge_sources" TO "anon";
GRANT ALL ON TABLE "public"."knowledge_sources" TO "authenticated";
GRANT ALL ON TABLE "public"."knowledge_sources" TO "service_role";



GRANT ALL ON TABLE "public"."organization_invitations" TO "anon";
GRANT ALL ON TABLE "public"."organization_invitations" TO "authenticated";
GRANT ALL ON TABLE "public"."organization_invitations" TO "service_role";



GRANT ALL ON TABLE "public"."organization_members" TO "anon";
GRANT ALL ON TABLE "public"."organization_members" TO "authenticated";
GRANT ALL ON TABLE "public"."organization_members" TO "service_role";



GRANT ALL ON TABLE "public"."organization_scraped_urls" TO "anon";
GRANT ALL ON TABLE "public"."organization_scraped_urls" TO "authenticated";
GRANT ALL ON TABLE "public"."organization_scraped_urls" TO "service_role";



GRANT ALL ON TABLE "public"."organization_scraping_metadata" TO "anon";
GRANT ALL ON TABLE "public"."organization_scraping_metadata" TO "authenticated";
GRANT ALL ON TABLE "public"."organization_scraping_metadata" TO "service_role";



GRANT ALL ON TABLE "public"."pages" TO "anon";
GRANT ALL ON TABLE "public"."pages" TO "authenticated";
GRANT ALL ON TABLE "public"."pages" TO "service_role";



GRANT ALL ON TABLE "public"."processing_errors" TO "anon";
GRANT ALL ON TABLE "public"."processing_errors" TO "authenticated";
GRANT ALL ON TABLE "public"."processing_errors" TO "service_role";



GRANT ALL ON TABLE "public"."session_insights" TO "anon";
GRANT ALL ON TABLE "public"."session_insights" TO "authenticated";
GRANT ALL ON TABLE "public"."session_insights" TO "service_role";



GRANT ALL ON TABLE "public"."session_recordings" TO "anon";
GRANT ALL ON TABLE "public"."session_recordings" TO "authenticated";
GRANT ALL ON TABLE "public"."session_recordings" TO "service_role";



GRANT ALL ON TABLE "public"."session_recordings_with_insights" TO "anon";
GRANT ALL ON TABLE "public"."session_recordings_with_insights" TO "authenticated";
GRANT ALL ON TABLE "public"."session_recordings_with_insights" TO "service_role";



GRANT ALL ON TABLE "public"."session_token_usage" TO "anon";
GRANT ALL ON TABLE "public"."session_token_usage" TO "authenticated";
GRANT ALL ON TABLE "public"."session_token_usage" TO "service_role";



GRANT ALL ON TABLE "public"."session_transcript_entries" TO "anon";
GRANT ALL ON TABLE "public"."session_transcript_entries" TO "authenticated";
GRANT ALL ON TABLE "public"."session_transcript_entries" TO "service_role";



GRANT ALL ON TABLE "public"."users" TO "anon";
GRANT ALL ON TABLE "public"."users" TO "authenticated";
GRANT ALL ON TABLE "public"."users" TO "service_role";



GRANT ALL ON TABLE "public"."walkthroughs" TO "anon";
GRANT ALL ON TABLE "public"."walkthroughs" TO "authenticated";
GRANT ALL ON TABLE "public"."walkthroughs" TO "service_role";









ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON SEQUENCES TO "postgres";
ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON SEQUENCES TO "anon";
ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON SEQUENCES TO "authenticated";
ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON SEQUENCES TO "service_role";






ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON FUNCTIONS TO "postgres";
ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON FUNCTIONS TO "anon";
ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON FUNCTIONS TO "authenticated";
ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON FUNCTIONS TO "service_role";






ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON TABLES TO "postgres";
ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON TABLES TO "anon";
ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON TABLES TO "authenticated";
ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public" GRANT ALL ON TABLES TO "service_role";






























-- stripped: \unrestrict xkKEWJjN0PDB10HvtDjWnokCG2HcXJRTByonaVw6ZpHpoBs01D1qeBYeoEKbDhf

RESET ALL;
