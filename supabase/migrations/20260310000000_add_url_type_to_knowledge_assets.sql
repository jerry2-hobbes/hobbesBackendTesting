-- Add url_type column to distinguish landing page vs documentation URL assets
ALTER TABLE organization_knowledge_assets ADD COLUMN url_type TEXT;
