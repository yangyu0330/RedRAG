"""Test-only loopback transport. Not installed with the product package."""

import http.client
import socket
import time
from urllib.parse import urlsplit

from redrag.connector.transport import ConnectorError, Response, _origin


class LocalFixtureTransport:
    def __init__(self, port):
        self.port = port

    def request(self, method, url, *, bound_origin, headers, body, budget):
        if _origin(url) != bound_origin:
            raise ConnectorError("target_mismatch")
        deadline = budget.claim()
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=max(0.001, deadline - time.monotonic()))
        try:
            connection.request(method, urlsplit(url).path or "/", body=body, headers=headers)
            response = connection.getresponse()
            data = response.read(budget.limits.response_bytes + 1)
            if len(data) > budget.limits.response_bytes:
                raise ConnectorError("response_too_large")
            return Response(response.status, data)
        except ConnectorError:
            raise
        except (socket.timeout, TimeoutError):
            raise ConnectorError("timeout") from None
        except (OSError, http.client.HTTPException):
            raise ConnectorError("connection_failed") from None
        finally:
            connection.close()
