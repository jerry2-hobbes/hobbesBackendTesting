ALTER TABLE presentation_slides
ALTER COLUMN is_active SET DEFAULT false;

COMMENT ON COLUMN presentation_slides.is_active IS 'Whether this slide is available to agents; newly uploaded slides default to library until added to Agent';
