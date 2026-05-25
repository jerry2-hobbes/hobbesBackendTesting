-- Add session summary classification metadata and Langfuse sync fields.
-- Also store the resolved Langfuse trace ID on session_recordings for reliable linking.

ALTER TABLE session_sales_summary
ADD COLUMN IF NOT EXISTS classification_source TEXT,
ADD COLUMN IF NOT EXISTS classification_version INTEGER DEFAULT 1,
ADD COLUMN IF NOT EXISTS classified_at TIMESTAMPTZ,
ADD COLUMN IF NOT EXISTS langfuse_synced_at TIMESTAMPTZ,
ADD COLUMN IF NOT EXISTS langfuse_sync_error TEXT;

COMMENT ON COLUMN session_sales_summary.classification_source IS
'Source of summary classification (for example: session_summary_v1).';
COMMENT ON COLUMN session_sales_summary.classification_version IS
'Version number for summary classification logic.';
COMMENT ON COLUMN session_sales_summary.classified_at IS
'Timestamp when session summary classification fields were computed.';
COMMENT ON COLUMN session_sales_summary.langfuse_synced_at IS
'Timestamp when session summary classification markers were synced to Langfuse.';
COMMENT ON COLUMN session_sales_summary.langfuse_sync_error IS
'Last sync error while projecting classification markers to Langfuse.';

CREATE INDEX IF NOT EXISTS idx_session_sales_summary_classified_at
    ON session_sales_summary(classified_at DESC);

ALTER TABLE session_recordings
ADD COLUMN IF NOT EXISTS langfuse_trace_id TEXT;

COMMENT ON COLUMN session_recordings.langfuse_trace_id IS
'Resolved Langfuse trace ID associated with this session recording.';

CREATE INDEX IF NOT EXISTS idx_session_recordings_langfuse_trace_id
    ON session_recordings(langfuse_trace_id);
