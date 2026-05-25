-- Create presentation_decks and presentation_slides tables for managing sales/product presentations
-- Date: 2025-11-13
-- Description: Tables for storing presentation decks and individual slides with AI-extracted metadata

-- Create presentation_decks table
CREATE TABLE IF NOT EXISTS presentation_decks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,

    -- File information
    filename TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,

    -- Deck metadata
    total_slides INTEGER NOT NULL,
    storage_path TEXT NOT NULL,  -- Supabase storage path to original PPTX/PDF
    is_active BOOLEAN DEFAULT true,  -- Only one active deck per organization

    -- Timestamps
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Create presentation_slides table
CREATE TABLE IF NOT EXISTS presentation_slides (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    deck_id UUID NOT NULL REFERENCES presentation_decks(id) ON DELETE CASCADE,

    -- Slide metadata
    slide_number INTEGER NOT NULL,
    image_url TEXT NOT NULL,  -- Supabase public URL to slide image (PNG)

    -- AI-extracted content (from Gemini Vision)
    title TEXT NOT NULL,
    content_summary TEXT NOT NULL,
    key_points TEXT[] DEFAULT '{}',  -- Array of main bullet points
    visual_description TEXT NOT NULL,  -- Description of charts, diagrams, images
    topics TEXT[] DEFAULT '{}',  -- Array of topics/keywords

    -- Agent usage metadata
    use_case TEXT NOT NULL,  -- When the agent should show this slide

    -- Timestamps
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),

    -- Constraints
    UNIQUE(deck_id, slide_number)
);

-- Create indexes for efficient querying
CREATE INDEX idx_presentation_decks_org_id ON presentation_decks(organization_id);
CREATE INDEX idx_presentation_decks_org_active ON presentation_decks(organization_id, is_active) WHERE is_active = true;
CREATE INDEX idx_presentation_slides_deck_id ON presentation_slides(deck_id);
CREATE INDEX idx_presentation_slides_slide_number ON presentation_slides(deck_id, slide_number);

-- Create updated_at trigger for presentation_decks
CREATE OR REPLACE FUNCTION update_presentation_decks_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER presentation_decks_updated_at
    BEFORE UPDATE ON presentation_decks
    FOR EACH ROW
    EXECUTE FUNCTION update_presentation_decks_updated_at();

-- Add table comments
COMMENT ON TABLE presentation_decks IS 'Stores sales/product presentation decks for organizations';
COMMENT ON TABLE presentation_slides IS 'Stores individual slides with AI-extracted metadata for agent usage';

-- Add column comments
COMMENT ON COLUMN presentation_decks.is_active IS 'Only one active deck per organization - shown to agents during calls';
COMMENT ON COLUMN presentation_slides.use_case IS 'When agent should show this slide (e.g., "pricing questions", "technical architecture")';
COMMENT ON COLUMN presentation_slides.key_points IS 'Main bullet points or takeaways extracted from slide';
COMMENT ON COLUMN presentation_slides.topics IS 'Topics and keywords for matching user questions';
