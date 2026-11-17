"""Loopback-only local fixture addresses; this is not deployment configuration."""

from ipaddress import ip_address
from urllib.parse import urlsplit


def local_fixture_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "http" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Expected a loopback HTTP fixture URL")
    host = parsed.hostname.lower()
    try:
        loopback = host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise ValueError("Expected a loopback HTTP fixture URL")
    return url
