-- Migration: Add Email to Session Sales Summary
-- Description: Add email field to sales summary for easier lead tracking and export
-- Date: 2025-11-18

-- Add email column to session_sales_summary
ALTER TABLE session_sales_summary
ADD COLUMN email TEXT;

-- Create index for email lookups
CREATE INDEX idx_sales_summary_email ON session_sales_summary(email);

-- Backfill email from session_recordings for existing records
UPDATE session_sales_summary ss
SET email = sr.email
FROM session_recordings sr
WHERE ss.session_recording_id = sr.id
  AND sr.email IS NOT NULL
  AND ss.email IS NULL;

-- Add comment
COMMENT ON COLUMN session_sales_summary.email IS 'Customer/prospect email address for sales follow-up';
