-- Add background_screenshot_url field to sales_agents table
-- This field stores the URL to a background screenshot in Supabase storage
-- Used by the widget to display a custom background image in the sales experience panel

ALTER TABLE sales_agents
ADD COLUMN background_screenshot_url TEXT;

COMMENT ON COLUMN sales_agents.background_screenshot_url IS 'URL to background screenshot in Supabase storage for widget display';
