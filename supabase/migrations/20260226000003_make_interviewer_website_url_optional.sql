-- Make website_url optional on onboarding_interviewers.
-- Interviewers can now be created from PDFs, videos, or KB URLs alone
-- without requiring a website URL.
ALTER TABLE onboarding_interviewers ALTER COLUMN website_url DROP NOT NULL;
