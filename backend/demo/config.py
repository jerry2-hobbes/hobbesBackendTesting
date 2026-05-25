"""Shared configuration helpers for the bundled Hobbes demo tenant."""

from __future__ import annotations

import os
from pathlib import Path
from uuid import UUID

DEMO_ORGANIZATION_ID = UUID("e8520687-c73b-4331-a6c1-e2fc534cdc20")
DEMO_ASSET_BASE_URL = "/api/demo/assets"
DEMO_ASSET_ROOT = Path(__file__).resolve().parents[1] / "demo_assets"


def demo_asset_url(path: str) -> str:
    """Return the stable public route for a bundled demo asset."""
    return f"{DEMO_ASSET_BASE_URL}/{path.lstrip('/')}"


def demo_mode_enabled() -> bool:
    value = os.getenv("HOBBES_DEMO_MODE", os.getenv("HOBBES_DEMO_MOCK_EXTERNALS", ""))
    return value.strip().lower() in {"1", "true", "yes", "on"}
