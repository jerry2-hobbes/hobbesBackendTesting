-- ENG-329: split the wordmark used in the widget into two separate assets
-- (light header wordmark vs. cover-image wordmark) and make the small dark
-- circle behind the launcher icon configurable. All columns are nullable so
-- existing rows keep current behavior; the widget falls back to
-- entry_modal_logo_url when header_logo_url is NULL and uses its built-in
-- default when launcher_icon_bg_color is NULL.

ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS header_logo_url TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS launcher_icon_bg_color TEXT;
ALTER TABLE onboarding_agent_templates ADD COLUMN IF NOT EXISTS header_logo_url TEXT;
ALTER TABLE onboarding_agent_templates ADD COLUMN IF NOT EXISTS launcher_icon_bg_color TEXT;

COMMENT ON COLUMN sales_agents.header_logo_url IS 'URL to the light wordmark shown in the top-left of the widget launcher header. Falls back to entry_modal_logo_url when NULL.';
COMMENT ON COLUMN sales_agents.launcher_icon_bg_color IS 'CSS color (hex/rgba) for the small circle behind the launcher icon. NULL falls back to the widget default.';
COMMENT ON COLUMN onboarding_agent_templates.header_logo_url IS 'URL to the light wordmark shown in the top-left of the widget launcher header. Mirrors sales_agents.header_logo_url.';
COMMENT ON COLUMN onboarding_agent_templates.launcher_icon_bg_color IS 'CSS color for the launcher icon background circle. Mirrors sales_agents.launcher_icon_bg_color.';
