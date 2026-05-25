-- Add recap_email field to sales_agents table
-- This field stores the email address from which recap/summary emails are sent
-- If not set, no recap emails will be sent for this agent

ALTER TABLE sales_agents
ADD COLUMN recap_email TEXT NULL;

COMMENT ON COLUMN sales_agents.recap_email IS 'Email address from which session recap/summary emails are sent. If NULL, recap emails are disabled for this agent.';
