"""
Utility for extracting geographical information from IP addresses.
"""

import logging
from typing import Dict, Optional, Tuple
import httpx

logger = logging.getLogger(__name__)

class GeoLocationService:
    """Service for getting geographical information from IP addresses."""

    # Simple in-memory cache for geo lookups
    _geo_cache: Dict[str, Tuple[Optional[str], Optional[str], Optional[str]]] = {}

    @staticmethod
    async def get_location_from_ip(ip_address: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        """
        Get country and region from IP address using a free geolocation API.
        Returns (country_code, region) tuple.

        Args:
            ip_address: The IP address to lookup

        Returns:
            Tuple of (country_code, region, city) or (None, None, None) if lookup fails
        """
        if not ip_address or ip_address in ["localhost", "testclient"]:
            return None, None, None

            # For local development, return mock data for localhost
        if ip_address == "127.0.0.1":
            logger.info("Local development detected, returning mock geo data")
            return "US", "California", "San Francisco"

        # Check cache first
        if ip_address in GeoLocationService._geo_cache:
            return GeoLocationService._geo_cache[ip_address]

        try:
            # Using ip-api.com free tier (no API key required, 45 requests per minute)
            # Alternative services: ipapi.co, ipgeolocation.io, freegeoip.app
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"http://ip-api.com/json/{ip_address}",
                    timeout=2.0  # Quick timeout to not slow down requests
                )

                if response.status_code == 200:
                    data = response.json()
                    if data.get("status") == "success":
                        country_code = data.get("countryCode")
                        region = data.get("regionName") or data.get("region")
                        city = data.get("city")
                        # Cache the result
                        result = (country_code, region, city)
                        GeoLocationService._geo_cache[ip_address] = result
                        logger.info(f"Got geolocation for IP {ip_address}: {country_code}, {region}, {city}")
                        return result

        except Exception as e:
            logger.warning(f"Failed to get geolocation for IP {ip_address}: {e}")

        return None, None, None

    @staticmethod
    def extract_client_ip(request) -> str:
        """
        Extract the client's real IP address from the request.
        Handles various proxy headers.

        Args:
            request: FastAPI Request object

        Returns:
            The client's IP address
        """
        # Check common proxy headers first
        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for:
            # X-Forwarded-For can contain multiple IPs, take the first one
            return forwarded_for.split(",")[0].strip()

        # Check other proxy headers
        real_ip = request.headers.get("x-real-ip")
        if real_ip:
            return real_ip.strip()

        # CloudFlare header
        cf_connecting_ip = request.headers.get("cf-connecting-ip")
        if cf_connecting_ip:
            return cf_connecting_ip.strip()

        # Fall back to direct client IP
        if request.client and request.client.host:
            ip = request.client.host
            logger.info(f"Extracted IP from request.client: {ip}")
            return ip

        logger.warning("Could not extract IP from request")
        return "unknown"
