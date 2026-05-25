-- Add logic_operator field to explorer_view_filters table
-- This field determines how filters are combined (AND/OR)

-- Create enum for logic operators
CREATE TYPE logic_operator AS ENUM ('AND', 'OR');

-- Add logic_operator column to explorer_view_filters
ALTER TABLE explorer_view_filters
ADD COLUMN logic_operator logic_operator;

-- Add comment for documentation
COMMENT ON COLUMN explorer_view_filters.logic_operator IS 'Logic operator for combining with previous filters (AND/OR). Only present for 2nd+ filters, first filter has no logic operator';
