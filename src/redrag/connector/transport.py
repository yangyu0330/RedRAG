"""Public HTTPS transport with address pinning; no redirects or implicit retries."""

from dataclasses import dataclass, field
import http.client
import io
from ipaddress import ip_address, ip_network
import re
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

import certifi
import dns.exception
import dns.resolver

from redrag.service.settings import DeploymentSettings, DeploymentSettingsError


class ConnectorError(Exception):
    """A stable error category; never includes a URL, body, token or upstream error."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


# Conservative snapshot of IANA special-purpose prefixes (checked 2026-11-17).
# Some globally reachable special-purpose exceptions are deliberately denied.
_SPECIAL = tuple(ip_network(value) for value in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/24", "192.0.2.0/24", "192.31.196.0/24", "192.52.193.0/24", "192.88.99.0/24",
    "192.168.0.0/16", "192.175.48.0/24", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
    "224.0.0.0/4", "240.0.0.0/4", "::/128", "::1/128", "::ffff:0:0/96", "64:ff9b::/96",
    "64:ff9b:1::/48", "100::/64", "100:0:0:1::/64", "2001::/23", "2001:db8::/32", "2002::/16",
    "2620:4f:8000::/48", "3fff::/20", "5f00::/16", "fc00::/7", "fe80::/10", "ff00::/8",
))


def _public(address) -> bool:
    return (
        address.is_global
        and not any((address.is_private, address.is_reserved, address.is_loopback, address.is_link_local,
                     address.is_multicast, address.is_unspecified))
        and not any(address.version == net.version and address in net for net in _SPECIAL)
    )


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ConnectorError("timeout")
    return remaining


def _origin(url: str) -> tuple[str, int]:
    try:
        DeploymentSettings(url)
        parsed = urlsplit(url)
        return parsed.hostname.lower().rstrip("."), parsed.port or 443
    except (DeploymentSettingsError, ValueError, AttributeError):
        raise ConnectorError("invalid_target") from None


def _resolve_public(host: str, deadline: float):
    try:
        address = ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        if not _public(address):
            raise ConnectorError("blocked_address")
        return [address]
    try:
        resolver = dns.resolver.Resolver(configure=True)
        resolver.cache = None
        addresses = []
        for record_type in ("A", "AAAA"):
            answer = resolver.resolve(host + ".", record_type, lifetime=_remaining(deadline), search=False, raise_on_no_answer=False)
            if answer.rrset is not None:
                addresses.extend(ip_address(record.address) for record in answer)
        if not addresses:
            raise ConnectorError("connection_failed")
        if any(not _public(item) for item in addresses):
            raise ConnectorError("blocked_address")
        return list(dict.fromkeys(addresses))
    except ConnectorError:
        raise
    except dns.exception.Timeout:
        raise ConnectorError("timeout") from None
    except (dns.exception.DNSException, ValueError, OSError):
        raise ConnectorError("connection_failed") from None


@dataclass(frozen=True)
class Limits:
    """Callers may lower, but cannot raise, the initial service ceilings."""

    max_calls: int = 600
    request_seconds: float = 60
    run_seconds: float = 3600
    response_bytes: int = 1024 * 1024
    request_bytes: int = 64 * 1024

    def __post_init__(self):
        values = (
            (self.max_calls, 600, int), (self.request_seconds, 60, (int, float)),
            (self.run_seconds, 3600, (int, float)), (self.response_bytes, 1024 * 1024, int),
            (self.request_bytes, 64 * 1024, int),
        )
        if any(isinstance(value, bool) or not isinstance(value, types) or not 0 < value <= maximum for value, maximum, types in values):
            raise ConnectorError("invalid_limits")


class Budget:
    def __init__(self, limits: Limits):
        self._limits = limits
        self._end = time.monotonic() + limits.run_seconds
        self._calls = 0
        self._lock = threading.Lock()

    def claim(self) -> float:
        with self._lock:
            if self._calls >= self._limits.max_calls:
                raise ConnectorError("call_limit")
            _remaining(self._end)
            self._calls += 1
            return min(self._end, time.monotonic() + self._limits.request_seconds)

    def before_target_post(self, scope: dict[str, str]) -> None:
        """Optional durable boundary invoked before a target query POST."""

    def before_unscoped_post(self) -> None:
        """Optional durable boundary for a preflight POST without an attempt."""

    @property
    def calls(self) -> int:
        with self._lock:
            return self._calls

    @property
    def limits(self) -> Limits:
        return self._limits


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes = field(repr=False)


class _DeadlineReader(io.RawIOBase):
    def __init__(self, owner, deadline):
        super().__init__()
        self._owner = owner
        self._deadline = deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        self._owner._sock.settimeout(_remaining(self._deadline))
        chunk = self._owner._sock.recv(len(buffer))
        buffer[:len(chunk)] = chunk
        return len(chunk)

    def close(self):
        if not self.closed:
            self._owner._release_reader()
        super().close()


class _DeadlineSocket:
    def __init__(self, sock, deadline):
        self._sock, self._deadline = sock, deadline
        self._readers = 0
        self._closing = False

    def sendall(self, data):
        self._sock.settimeout(_remaining(self._deadline))
        self._sock.sendall(data)

    def makefile(self, mode):
        if mode != "rb":
            raise ConnectorError("connection_failed")
        self._readers += 1
        return io.BufferedReader(_DeadlineReader(self, self._deadline))

    def _release_reader(self):
        self._readers -= 1
        if self._closing and not self._readers:
            self._sock.close()

    def close(self):
        self._closing = True
        if not self._readers:
            self._sock.close()


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, address, deadline):
        super().__init__(host, port=443, timeout=_remaining(deadline))
        self.set_debuglevel(0)
        self._address, self._deadline = address, deadline

    def connect(self):
        family = socket.AF_INET if self._address.version == 4 else socket.AF_INET6
        raw = socket.socket(family, socket.SOCK_STREAM)
        try:
            raw.settimeout(_remaining(self._deadline))
            sockaddr = (str(self._address), 443) if family == socket.AF_INET else (str(self._address), 443, 0, 0)
            raw.connect(sockaddr)
            peer = ip_address(raw.getpeername()[0])
            if peer != self._address or not _public(peer):
                raise ConnectorError("blocked_address")
            # PROTOCOL_TLS_CLIENT verifies certificates and the original hostname.
            # Unlike create_default_context, it does not enable SSLKEYLOGFILE.
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_verify_locations(cafile=certifi.where())
            raw.settimeout(_remaining(self._deadline))
            secured = context.wrap_socket(raw, server_hostname=self.host)
            self.sock = _DeadlineSocket(secured, self._deadline)
        except BaseException:
            raw.close()
            raise


class PublicHTTPS:
    """The deployment transport; it does not accept a local/test mode."""

    def request(self, method: str, url: str, *, bound_origin: tuple[str, int], headers: dict[str, str], body: bytes | None, budget: Budget) -> Response:
        limits = budget.limits
        if method not in {"GET", "POST"} or _origin(url) != bound_origin:
            raise ConnectorError("target_mismatch")
        if body is not None and len(body) > limits.request_bytes:
            raise ConnectorError("request_too_large")
        forbidden = {"host", "connection", "content-length", "transfer-encoding", "proxy-authorization", "cookie", "accept-encoding"}
        if any(
            not isinstance(key, str) or not isinstance(value, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key)
            or key.lower() in forbidden or len(value) > 8192 or any(ord(char) < 32 or ord(char) == 127 for char in value)
            for key, value in headers.items()
        ):
            raise ConnectorError("invalid_headers")
        if len({key.lower() for key in headers}) != len(headers):
            raise ConnectorError("invalid_headers")
        deadline = budget.claim()
        connection = None
        response = None
        try:
            host = bound_origin[0]
            addresses = _resolve_public(host, deadline)
            # Exactly one address and one HTTP attempt; no target retry or DNS re-resolution.
            connection = _PinnedHTTPSConnection(host, addresses[0], deadline)
            path = urlsplit(url).path or "/"
            connection.request(method, path, body=body, headers={**headers, "Accept-Encoding": "identity"})
            response = connection.getresponse()
            if 300 <= response.status < 400:
                raise ConnectorError("redirect_blocked")
            length_headers = response.headers.get_all("Content-Length", [])
            transfer_headers = response.headers.get_all("Transfer-Encoding", [])
            if len(length_headers) > 1 or len(transfer_headers) > 1 or (length_headers and transfer_headers):
                raise ConnectorError("invalid_response")
            if transfer_headers and transfer_headers[0].lower().strip() != "chunked":
                raise ConnectorError("invalid_response")
            if length_headers:
                length = length_headers[0]
                if not length.isascii() or not length.isdigit() or len(length) > 20:
                    raise ConnectorError("invalid_response")
                if int(length) > limits.response_bytes:
                    raise ConnectorError("response_too_large")
            encoding = response.getheader("Content-Encoding", "identity").strip().lower()
            if encoding != "identity":
                raise ConnectorError("invalid_response")
            output = bytearray()
            while True:
                _remaining(deadline)
                chunk = response.read1(min(65536, limits.response_bytes + 1 - len(output)))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > limits.response_bytes:
                    raise ConnectorError("response_too_large")
            if length_headers and len(output) != int(length_headers[0]):
                raise ConnectorError("invalid_response")
            return Response(response.status, bytes(output))
        except ConnectorError:
            raise
        except (socket.timeout, TimeoutError):
            raise ConnectorError("timeout") from None
        except ssl.SSLError:
            raise ConnectorError("tls_failed") from None
        except (OSError, http.client.HTTPException, ValueError, UnicodeError):
            raise ConnectorError("connection_failed") from None
        finally:
            if response is not None:
                response.close()
            if connection is not None:
                connection.close()
