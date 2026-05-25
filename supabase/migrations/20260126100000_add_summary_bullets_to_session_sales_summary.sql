-- Migration: Add summary_bullets to session_sales_summary
-- Date: 2026-01-16
-- Description: Adds summary_bullets column for concise Slack notifications
--              AI generates 3 bullet points directly for better quality

-- ============================================================================
-- ADD COLUMN
-- ============================================================================

ALTER TABLE session_sales_summary
ADD COLUMN IF NOT EXISTS summary_bullets TEXT[];

-- ============================================================================
-- COMMENT
-- ============================================================================
COMMENT ON COLUMN session_sales_summary.summary_bullets IS '3 concise bullet points (max 100 chars each) for Slack notifications - AI-generated';
