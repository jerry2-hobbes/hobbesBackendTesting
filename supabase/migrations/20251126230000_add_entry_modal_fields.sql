-- Add entry modal customization fields to sales_agents table
-- These fields allow organizations to customize the email capture modal

ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS entry_modal_logo_url TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS entry_modal_title TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS entry_modal_description TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS entry_modal_button_text TEXT;

COMMENT ON COLUMN sales_agents.entry_modal_logo_url IS 'URL to custom logo in Supabase storage';
COMMENT ON COLUMN sales_agents.entry_modal_title IS 'Custom title for email capture modal, e.g., Experience Acme Corp';
COMMENT ON COLUMN sales_agents.entry_modal_description IS 'Custom description for email capture modal';
COMMENT ON COLUMN sales_agents.entry_modal_button_text IS 'Custom button text, defaults to Start Your Personalized Demo';
