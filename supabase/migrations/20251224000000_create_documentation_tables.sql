-- Create documentation tables for storing crawled documentation content
-- This enables LLM agents to answer questions directly from documentation

-- Table 1: Organization Documentation Sources
CREATE TABLE organization_documentation_sources (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,

    base_url TEXT NOT NULL,
    source_name TEXT NOT NULL,

    -- Crawling metadata
    last_crawled_at TIMESTAMPTZ,
    crawl_status TEXT NOT NULL DEFAULT 'pending',
    total_pages_crawled INTEGER DEFAULT 0,
    crawl_error_message TEXT,

    is_active BOOLEAN DEFAULT true,

    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),

    UNIQUE(organization_id, base_url)
);

CREATE INDEX idx_org_doc_sources_org_id ON organization_documentation_sources(organization_id);
CREATE INDEX idx_org_doc_sources_active ON organization_documentation_sources(is_active);

-- Table 2: Documentation Pages
CREATE TABLE documentation_pages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    documentation_source_id UUID NOT NULL REFERENCES organization_documentation_sources(id) ON DELETE CASCADE,

    url TEXT NOT NULL,
    path TEXT NOT NULL,

    title TEXT NOT NULL,
    description TEXT,
    category TEXT,

    content TEXT,  -- Full page content from Exa

    word_count INTEGER,

    last_crawled_at TIMESTAMPTZ,
    crawl_checksum TEXT,

    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),

    UNIQUE(documentation_source_id, path)
);

CREATE INDEX idx_doc_pages_source_id ON documentation_pages(documentation_source_id);
CREATE INDEX idx_doc_pages_category ON documentation_pages(category);
CREATE INDEX idx_doc_pages_path ON documentation_pages(path);
CREATE INDEX idx_doc_pages_content_search ON documentation_pages USING gin(to_tsvector('english', content));

-- Enable Row Level Security
ALTER TABLE organization_documentation_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE documentation_pages ENABLE ROW LEVEL SECURITY;

-- RLS policies for organization_documentation_sources
CREATE POLICY "Users can view doc sources for their org" ON organization_documentation_sources
    FOR SELECT USING (organization_id IN (
        SELECT organization_id FROM organization_members WHERE user_id = auth.uid()
    ));

CREATE POLICY "Service role can manage doc sources" ON organization_documentation_sources
    FOR ALL USING (true);

-- RLS policies for documentation_pages
CREATE POLICY "Users can view doc pages for their org" ON documentation_pages
    FOR SELECT USING (
        documentation_source_id IN (
            SELECT id FROM organization_documentation_sources
            WHERE organization_id IN (
                SELECT organization_id FROM organization_members WHERE user_id = auth.uid()
            )
        )
    );

CREATE POLICY "Service role can manage doc pages" ON documentation_pages
    FOR ALL USING (true);
