ALTER TABLE organization_knowledge_assets
  ADD COLUMN IF NOT EXISTS documentation_source_id UUID
  REFERENCES organization_documentation_sources(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_org_knowledge_assets_documentation_source_id
  ON organization_knowledge_assets(documentation_source_id);

CREATE INDEX IF NOT EXISTS idx_org_knowledge_assets_org_url_type
  ON organization_knowledge_assets(organization_id, url_type);
