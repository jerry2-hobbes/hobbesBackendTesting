"""Tests for knowledge asset URL validation (SSRF prevention)."""

import pytest
from pydantic import ValidationError

from knowledge.schemas import CreateUrlAssetRequest

pytestmark = pytest.mark.unit

_VALID_ORG_ID = "00000000-0000-0000-0000-000000000001"


def _make_url_request(url: str) -> CreateUrlAssetRequest:
    return CreateUrlAssetRequest(organization_id=_VALID_ORG_ID, url=url)


def test_valid_https_url():
    req = _make_url_request("https://example.com/docs")
    assert req.url == "https://example.com/docs"


def test_valid_http_url():
    req = _make_url_request("http://example.com/page")
    assert req.url == "http://example.com/page"


def test_missing_scheme_rejected():
    with pytest.raises(ValidationError, match="http.*https"):
        _make_url_request("example.com")


def test_ftp_scheme_rejected():
    with pytest.raises(ValidationError, match="http.*https"):
        _make_url_request("ftp://example.com/file")


def test_localhost_blocked():
    with pytest.raises(ValidationError, match="blocked host"):
        _make_url_request("http://localhost/admin")


def test_loopback_ip_blocked():
    with pytest.raises(ValidationError, match="blocked host"):
        _make_url_request("http://127.0.0.1/secret")


def test_private_ip_blocked():
    with pytest.raises(ValidationError, match="private"):
        _make_url_request("http://192.168.1.1/internal")


def test_metadata_endpoint_blocked():
    with pytest.raises(ValidationError, match="blocked host"):
        _make_url_request("http://169.254.169.254/latest/meta-data/")
