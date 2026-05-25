"""CORS handling for public widget endpoints.

The global CORSMiddleware in ``main.py`` intentionally restricts origins to
Hobbes-owned domains (see commit a55936ea) to prevent any website from making
authenticated requests on behalf of a logged-in user.

The widget, however, is embedded on third-party customer sites
(e.g. salonscale.com). Its public endpoints do not authenticate the caller and
return only non-sensitive data, so blocking foreign origins at the CORS layer
breaks every customer embed.

This middleware opens CORS (any origin, no credentials) on a small,
explicit allowlist of public widget paths and short-circuits the preflight so
the downstream strict CORSMiddleware never rejects them. All other paths are
passed through untouched.
"""

from __future__ import annotations

import re
from typing import Iterable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp


# Paths the embedded widget fetches from customer origins. Each entry is
# matched as a regex against ``request.url.path``. Keep this list tight - only
# endpoints that are already public (no ``get_current_user`` dependency) and
# that return non-sensitive data should live here.
PUBLIC_WIDGET_PATH_PATTERNS: tuple[str, ...] = (
    # Widget config + demo/org resolution used to render the entry modal.
    r"^/api/organizations/[^/]+/sales-agent/widget-config$",
    r"^/api/organizations/demo/resolve$",
    r"^/api/organizations/demo/[^/]+$",
    # Context pack public endpoint used by the widget for pre-fill + context.
    r"^/api/organizations/[^/]+/context-packs/[^/]+/public$",
    # Browser voice call lifecycle used by the embedded widget.
    r"^/api/phone/browser/calls/start$",
    r"^/api/phone/calls/[^/]+/end$",
    r"^/api/phone/calls/[^/]+/skip-research$",
    # Email classification used to decide whether to run company research.
    r"^/api/email-checker/classify$",
    # Widget static assets + demo onboarding steps served from the backend.
    r"^/api/widget/.+$",
)


class PublicWidgetCORSMiddleware(BaseHTTPMiddleware):
    """Apply permissive CORS to the widget's public endpoints.

    For paths matching :data:`PUBLIC_WIDGET_PATH_PATTERNS`:

    * Preflight (``OPTIONS``) requests are answered directly with
      ``Access-Control-Allow-Origin: <origin>`` and the requested method/headers
      echoed back, bypassing the strict CORSMiddleware.
    * For the actual request, CORS headers on the response are overridden so
      the browser accepts the response regardless of origin. Credentials are
      explicitly *not* allowed on these endpoints.

    Non-widget paths fall through to the downstream middleware stack unchanged.
    """

    def __init__(
        self,
        app: ASGIApp,
        path_patterns: Iterable[str] = PUBLIC_WIDGET_PATH_PATTERNS,
    ) -> None:
        super().__init__(app)
        self._patterns = tuple(re.compile(p) for p in path_patterns)

    def _is_public_widget_path(self, path: str) -> bool:
        return any(pattern.match(path) for pattern in self._patterns)

    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        origin = request.headers.get("origin")
        if not origin or not self._is_public_widget_path(request.url.path):
            return await call_next(request)

        if request.method == "OPTIONS":
            requested_method = request.headers.get(
                "access-control-request-method", "GET, POST, OPTIONS"
            )
            requested_headers = request.headers.get(
                "access-control-request-headers", "*"
            )
            return Response(
                status_code=200,
                headers={
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Methods": requested_method,
                    "Access-Control-Allow-Headers": requested_headers,
                    "Access-Control-Max-Age": "600",
                    "Vary": "Origin",
                },
            )

        response = await call_next(request)
        response.headers["Access-Control-Allow-Origin"] = origin
        # Public widget endpoints do not authenticate the caller. Drop any
        # credentials header the downstream middleware may have set - mixing
        # ``Access-Control-Allow-Origin: <foreign>`` with
        # ``Access-Control-Allow-Credentials: true`` is a browser-rejected
        # combination and also the misconfiguration a55936ea was meant to
        # prevent.
        if "Access-Control-Allow-Credentials" in response.headers:
            del response.headers["Access-Control-Allow-Credentials"]

        existing_vary = response.headers.get("Vary")
        if existing_vary:
            vary_values = {v.strip() for v in existing_vary.split(",") if v.strip()}
            if "Origin" not in vary_values:
                vary_values.add("Origin")
            response.headers["Vary"] = ", ".join(sorted(vary_values))
        else:
            response.headers["Vary"] = "Origin"

        return response
