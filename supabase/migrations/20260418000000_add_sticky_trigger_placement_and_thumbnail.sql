-- Add placement + hover-thumbnail fields to the sticky widget trigger customization.
-- Both columns are nullable; the widget renders bottom-center and hides the
-- hover thumbnail when values are NULL, so existing rows keep current behavior.

ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS sticky_trigger_placement TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS sticky_trigger_thumbnail_url TEXT;

-- Enforce the allowed placement enum at the database layer. NULL is permitted
-- so legacy rows remain valid and the widget can apply its own default.
ALTER TABLE sales_agents
    DROP CONSTRAINT IF EXISTS sticky_trigger_placement_valid;

ALTER TABLE sales_agents
    ADD CONSTRAINT sticky_trigger_placement_valid
    CHECK (
        sticky_trigger_placement IS NULL
        OR sticky_trigger_placement IN (
            'top-left',
            'top-center',
            'top-right',
            'bottom-left',
            'bottom-center',
            'bottom-right'
        )
    );

COMMENT ON COLUMN sales_agents.sticky_trigger_placement IS 'Widget launcher placement; one of top-left/top-center/top-right/bottom-left/bottom-center/bottom-right. NULL falls back to bottom-center on the widget.';
COMMENT ON COLUMN sales_agents.sticky_trigger_thumbnail_url IS '16:9 thumbnail URL shown when the trigger pill is hovered. NULL disables the hover preview.';
