-- Add per-slide catalog lifecycle for presentation assets.

ALTER TABLE presentation_slides
ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true;

CREATE INDEX IF NOT EXISTS idx_presentation_slides_deck_active
ON presentation_slides(deck_id, is_active)
WHERE is_active = true;

COMMENT ON COLUMN presentation_slides.is_active IS 'Whether this slide is available to agents when its parent deck is active';
