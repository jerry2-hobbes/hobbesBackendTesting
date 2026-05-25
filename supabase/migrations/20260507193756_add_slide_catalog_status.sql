ALTER TABLE public.presentation_slides
ADD COLUMN IF NOT EXISTS catalog_status text;

UPDATE public.presentation_slides
SET catalog_status = CASE
  WHEN is_active IS TRUE THEN 'active'
  ELSE 'library_only'
END
WHERE catalog_status IS NULL;

UPDATE public.presentation_slides
SET is_active = (catalog_status = 'active');

ALTER TABLE public.presentation_slides
ALTER COLUMN catalog_status SET DEFAULT 'pending';

ALTER TABLE public.presentation_slides
ALTER COLUMN catalog_status SET NOT NULL;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'presentation_slides_catalog_status_check'
      AND conrelid = 'public.presentation_slides'::regclass
  ) THEN
    ALTER TABLE public.presentation_slides
    ADD CONSTRAINT presentation_slides_catalog_status_check
    CHECK (catalog_status IN ('active', 'pending', 'library_only', 'ignored'));
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_presentation_slides_deck_catalog_status
ON public.presentation_slides(deck_id, catalog_status);

COMMENT ON COLUMN public.presentation_slides.catalog_status IS
'Agent Assets lifecycle status for slides: active, pending, library_only, or ignored. Only active slides are prompt-facing.';
