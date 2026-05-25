-- Migration: Add sales status fields to session_sales_summary
-- Date: 2026-01-30
-- Description: Adds qualification, booking, session status columns and qualification reason

-- ============================================================================
-- ADD COLUMNS
-- ============================================================================

ALTER TABLE session_sales_summary
ADD COLUMN IF NOT EXISTS qualification_status TEXT,
ADD COLUMN IF NOT EXISTS booked_status TEXT,
ADD COLUMN IF NOT EXISTS session_status TEXT,
ADD COLUMN IF NOT EXISTS qualification_reason TEXT,
ADD COLUMN IF NOT EXISTS updated_qualification_status TEXT;

COMMENT ON COLUMN session_sales_summary.qualification_status IS 'qualified | unqualified | unknown';
COMMENT ON COLUMN session_sales_summary.booked_status IS 'booked | not_booked';
COMMENT ON COLUMN session_sales_summary.session_status IS 'active | inactive';
COMMENT ON COLUMN session_sales_summary.qualification_reason IS 'brief explanation of qualification status';
COMMENT ON COLUMN session_sales_summary.updated_qualification_status IS 'user-updated qualification status override';

-- ============================================================================
-- BACKFILL
-- ============================================================================

UPDATE session_sales_summary
SET qualification_status = CASE
    WHEN outcome = 'qualified' THEN 'qualified'
    WHEN outcome = 'unqualified' THEN 'unqualified'
    WHEN outcome = 'booked' THEN 'qualified'
    WHEN outcome = 'nurture' THEN 'unknown'
    ELSE 'unknown'
END
WHERE qualification_status IS NULL;

UPDATE session_sales_summary s
SET booked_status = CASE
    WHEN EXISTS (
        SELECT 1
        FROM session_transcript_entries t
        WHERE t.session_recording_id = s.session_recording_id
          AND t.speaker = 'user'
          AND t.text ILIKE '%User booked meeting:%'
    ) THEN 'booked'
    ELSE 'not_booked'
END
WHERE booked_status IS NULL;

UPDATE session_sales_summary s
SET session_status = CASE
    WHEN (
        SELECT COUNT(*)
        FROM session_transcript_entries t
        WHERE t.session_recording_id = s.session_recording_id
          AND t.speaker = 'user'
    ) >= 2 THEN 'active'
    ELSE 'inactive'
END
WHERE session_status IS NULL;
