-- Add sticky widget trigger customization fields to sales_agents table
-- These fields allow organizations to customize the sticky widget launch button

ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS sticky_trigger_icon_url TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS sticky_trigger_text TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS sticky_trigger_bg_color TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS sticky_trigger_text_color TEXT;

COMMENT ON COLUMN sales_agents.sticky_trigger_icon_url IS 'Favicon-sized square icon URL for sticky widget trigger pill';
COMMENT ON COLUMN sales_agents.sticky_trigger_text IS 'Custom CTA text for sticky trigger pill, defaults to Start Demo';
COMMENT ON COLUMN sales_agents.sticky_trigger_bg_color IS 'Background color hex for sticky trigger pill, defaults to #FFFFFF';
COMMENT ON COLUMN sales_agents.sticky_trigger_text_color IS 'Text color hex for sticky trigger pill, defaults to #111827';
