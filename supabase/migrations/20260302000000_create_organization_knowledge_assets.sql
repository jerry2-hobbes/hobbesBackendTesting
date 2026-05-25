-- Organization-level knowledge assets (PDFs, videos, URLs)
-- Managed on the Background page, selectable when creating training sessions.

CREATE TABLE organization_knowledge_assets (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
  created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  asset_type TEXT NOT NULL,            -- 'pdf' | 'video' | 'url'
  title TEXT,                          -- user-provided display name
  filename TEXT,                       -- original filename (files only)
  storage_path TEXT,                   -- permanent storage path (files only)
  url TEXT,                            -- source URL (url assets only)
  file_size_bytes INTEGER,
  summary TEXT,                        -- editable human-readable summary (auto-generated, then user-editable)
  processing_status TEXT NOT NULL DEFAULT 'pending',  -- pending | processing | completed | failed
  processing_error TEXT,
  extracted_content JSONB,             -- raw extracted text/data
  facets JSONB,                        -- structured business facets
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  processed_at TIMESTAMPTZ
);

CREATE INDEX idx_org_knowledge_assets_org ON organization_knowledge_assets(organization_id);

-- Add knowledge_asset_ids to interviewers so they reference org-level assets
ALTER TABLE onboarding_interviewers
  ADD COLUMN knowledge_asset_ids UUID[] DEFAULT '{}';
