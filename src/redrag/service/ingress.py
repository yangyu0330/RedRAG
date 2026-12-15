"""Explicit public browser ingress, separate from registered target egress."""

from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlsplit

from redrag.service.settings import DeploymentSettings


def _from_proxy(request, host, peer):
    return bool(
        request.client is not None
        and request.client.host == peer
        and request.headers.getlist("host") == [host]
        and request.headers.getlist("x-forwarded-proto") == ["https"]
        and not request.headers.getlist("forwarded")
        and not request.headers.getlist("x-forwarded-host")
    )


@dataclass(frozen=True)
class LoopbackProxy:
    """Caddy and the release services share one network namespace on a single PC.

    The ingress port belongs to the browser and SDK. Caddy replaces the upstream
    Host with the address alone, as it does for the public deployment.
    """

    port: int

    def __post_init__(self):
        if type(self.port) is not int or not 1024 <= self.port <= 65535:
            raise ValueError("Invalid HTTPS listener")

    @property
    def origin(self):
        return f"https://127.0.0.1:{self.port}"

    def accepts(self, request):
        return _from_proxy(request, "127.0.0.1", "127.0.0.1")


@dataclass(frozen=True)
class LoopbackTLS:
    """A dedicated, directly terminated HTTPS listener for an isolated local workspace."""

    port: int

    @property
    def origin(self):
        return f"https://127.0.0.1:{self.port}"

    def accepts(self, request):
        return bool(request.client and request.client.host == "127.0.0.1"
                    and request.scope.get("scheme") == "https"
                    and request.headers.getlist("host") == [f"127.0.0.1:{self.port}"]
                    and not any(h in request.headers for h in ("forwarded", "x-forwarded-proto", "x-forwarded-host")))


@dataclass(frozen=True)
class WebIngress:
    """TLS is terminated by one trusted, non-public upstream peer.

    Uvicorn must run with proxy_headers=False. The TLS proxy overwrites Host
    and X-Forwarded-Proto and never exposes the upstream listener publicly.
    Forwarded client IP headers are not authentication or authorization inputs.
    """

    origin: str
    proxy_peer: str = "127.0.0.1"

    def __post_init__(self):
        DeploymentSettings(self.origin)
        parsed = urlsplit(self.origin)
        if parsed.path or parsed.netloc != self.host or self.origin != "https://" + self.host:
            raise ValueError("Invalid public web origin")
        # A single loopback proxy is the first deployment contract. Supporting
        # arbitrary container CIDRs here would widen the trusted header boundary.
        if self.proxy_peer not in {"127.0.0.1", "::1"} or not ip_address(self.proxy_peer).is_loopback:
            raise ValueError("Invalid proxy peer")

    @property
    def host(self) -> str:
        return urlsplit(self.origin).hostname.lower()

    def accepts(self, request) -> bool:
        return _from_proxy(request, self.host, self.proxy_peer)
