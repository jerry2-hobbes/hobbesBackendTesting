# Widget Assets

This directory contains static assets served by the widget API to replace 
Storage URLs.

## Asset Migration Required

The following assets need to be downloaded from Storage and placed in this directory:

1. **Favicon.png** - Download from:
   `https://donsmfxdyzrgfyfrondj.supabase.co/storage/v1/object/public/syra-sourcer.firebasestorage.app/widget_assets/Favicon.png`

2. **HobbesLogo.png** - Download from:
   `https://donsmfxdyzrgfyfrondj.supabase.co/storage/v1/object/public/syra-sourcer.firebasestorage.app/widget_assets/HobbesLogo.png`

## API Usage

Assets are served via the endpoint: `GET /api/widget/assets/{asset_name}`

Examples:
- `GET /api/widget/assets/favicon.png` → serves `Favicon.png`
- `GET /api/widget/assets/hobbes-logo.png` → serves `HobbesLogo.png`

## Adding New Assets

1. Place the asset file in this directory
2. Add mapping in `widget/service.py` if the API name differs from the filename
3. Ensure proper media type is configured in the service