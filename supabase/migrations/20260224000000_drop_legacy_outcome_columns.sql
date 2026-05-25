-- Drop legacy outcome columns from session_sales_summary
-- These have been superseded by qualification_status, booked_status, and session_status
-- The AI pipeline (Gemini) never populated outcome, so all values are NULL

ALTER TABLE session_sales_summary DROP COLUMN IF EXISTS outcome;
ALTER TABLE session_sales_summary DROP COLUMN IF EXISTS outcome_reason;
