-- Add additional white-label fields to sales_agents table
-- These columns enable full customization of booking, integrations, and objection handling

ALTER TABLE sales_agents
ADD COLUMN IF NOT EXISTS booking_instructions TEXT,
ADD COLUMN IF NOT EXISTS integrations_list TEXT,
ADD COLUMN IF NOT EXISTS objection_responses TEXT,
ADD COLUMN IF NOT EXISTS calendar_link TEXT,
ADD COLUMN IF NOT EXISTS slide_talk_tracks TEXT;

-- Add comments for documentation
COMMENT ON COLUMN sales_agents.booking_instructions IS 'Qualification criteria, ICP, and meeting booking language';
COMMENT ON COLUMN sales_agents.integrations_list IS 'Custom list of supported integrations';
COMMENT ON COLUMN sales_agents.objection_responses IS 'Custom objection handling responses';
COMMENT ON COLUMN sales_agents.calendar_link IS 'Cal.com or other booking calendar URL';
COMMENT ON COLUMN sales_agents.slide_talk_tracks IS 'Custom slide presentation talk tracks and scripts';
