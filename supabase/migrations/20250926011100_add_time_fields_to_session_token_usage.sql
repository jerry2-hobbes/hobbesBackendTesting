-- Migration to add time fields to session_token_usage table
-- This migration safely adds columns only if they don't already exist

-- Add session_duration_s column if it doesn't exist
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_name = 'session_token_usage'
        AND column_name = 'session_duration_s'
    ) THEN
        ALTER TABLE session_token_usage
        ADD COLUMN session_duration_s INTEGER;

        RAISE NOTICE 'Added session_duration_s column to session_token_usage table';
    ELSE
        RAISE NOTICE 'session_duration_s column already exists in session_token_usage table';
    END IF;
END $$;

-- Add last_updated column if it doesn't exist
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_name = 'session_token_usage'
        AND column_name = 'last_updated'
    ) THEN
        ALTER TABLE session_token_usage
        ADD COLUMN last_updated TIMESTAMPTZ;

        RAISE NOTICE 'Added last_updated column to session_token_usage table';
    ELSE
        RAISE NOTICE 'last_updated column already exists in session_token_usage table';
    END IF;
END $$;

-- Add created_at column if it doesn't exist (with default value)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_name = 'session_token_usage'
        AND column_name = 'created_at'
    ) THEN
        ALTER TABLE session_token_usage
        ADD COLUMN created_at TIMESTAMPTZ DEFAULT NOW();

        RAISE NOTICE 'Added created_at column to session_token_usage table';
    ELSE
        RAISE NOTICE 'created_at column already exists in session_token_usage table';
    END IF;
END $$;

-- Add a comment to describe the purpose of these columns
COMMENT ON COLUMN session_token_usage.session_duration_s IS 'Duration of the session in seconds';
COMMENT ON COLUMN session_token_usage.last_updated IS 'Timestamp when the token usage was last updated';
COMMENT ON COLUMN session_token_usage.created_at IS 'Timestamp when the record was created';