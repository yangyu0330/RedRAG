"""Initial deployment URL gate; this module does not make network requests.

DNS, the actual peer, redirect and TLS checks belong at the future connector's
network boundary. Passing this syntax gate does not authorize a connection.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from ipaddress import ip_address
import re
from urllib.parse import urlsplit


class DeploymentSettingsError(ValueError):
    """Invalid deployment configuration, without echoing its potentially secret value."""


_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_NUMERIC_LABEL = re.compile(r"(?:[0-9]+|0x[0-9a-f]+)\Z")


def _public_address(address) -> bool:
    return address.is_global and not any((
        address.is_private, address.is_reserved, address.is_loopback,
        address.is_link_local, address.is_multicast, address.is_unspecified,
    ))


def _validate_https_url(value: str) -> None:
    if not value or any(ord(ch) <= 32 or ord(ch) == 127 for ch in value) or "\\" in value:
        raise DeploymentSettingsError("Target URL is invalid")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise DeploymentSettingsError("Target URL is invalid") from None
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or port not in (None, 443)
        or "%" in parsed.netloc
    ):
        raise DeploymentSettingsError("Target must use a credential-free HTTPS URL")

    host = host.lower().rstrip(".")
    try:
        address = ip_address(host)
    except ValueError:
        labels = host.split(".")
        if (
            len(labels) < 2
            or len(host) > 253
            or any(not _LABEL.fullmatch(label) for label in labels)
            or all(_NUMERIC_LABEL.fullmatch(label) for label in labels)
            or host == "localhost"
            or host.endswith((".localhost", ".local"))
        ):
            raise DeploymentSettingsError("Target hostname is invalid") from None
    else:
        mapped = getattr(address, "ipv4_mapped", None)
        if not _public_address(address) or (mapped is not None and not _public_address(mapped)):
            raise DeploymentSettingsError("Target IP address must be public")


@dataclass(frozen=True)
class DeploymentSettings:
    """Production-only configuration; no environment switch enables test access."""

    target_url: str = field(repr=False)

    def __post_init__(self) -> None:
        _validate_https_url(self.target_url)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "DeploymentSettings":
        # Unknown REDRAG settings fail closed, including hypothetical dev toggles.
        if any(key.upper().startswith("REDRAG_") and key != "REDRAG_TARGET_URL" for key in env):
            raise DeploymentSettingsError("Unknown RedRAG deployment setting")
        value = env.get("REDRAG_TARGET_URL")
        if value is None:
            raise DeploymentSettingsError("REDRAG_TARGET_URL is required")
        return cls(target_url=value)
