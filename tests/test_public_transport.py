"""Network boundary checks; fixture addresses and tokens are synthetic."""

from email.message import Message
import http.client
import io
from ipaddress import ip_address
import socket
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dns.exception

import redrag.connector.transport as transport
from redrag.connector.transport import Budget, ConnectorError, Limits, PublicHTTPS


class _Answer:
    def __init__(self, addresses):
        self.rrset = bool(addresses) or None
        self._records = [SimpleNamespace(address=value) for value in addresses]

    def __iter__(self):
        return iter(self._records)


class _Response:
    def __init__(self, status=200, body=b"{}", headers=()):
        self.status = status
        self.headers = Message()
        for key, value in headers:
            self.headers.add_header(key, value)
        self._body = io.BytesIO(body)
        self.closed = False

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read1(self, size):
        return self._body.read(size)

    def close(self):
        self.closed = True


class PublicTransportTests(unittest.TestCase):
    def test_special_ranges_are_rejected_for_both_address_families(self):
        blocked = (
            "127.0.0.1", "10.0.0.1", "100.64.0.1", "169.254.169.254", "192.88.99.1", "224.0.0.1",
            "::1", "::ffff:8.8.8.8", "64:ff9b::a00:1", "2002:0a00:0001::", "3fff::1", "5f00::1", "ff02::1",
        )
        for value in blocked:
            with self.subTest(address=value):
                self.assertFalse(transport._public(ip_address(value)))
        self.assertTrue(transport._public(ip_address("8.8.8.8")))
        self.assertTrue(transport._public(ip_address("2606:4700:4700::1111")))

    def test_all_dns_answers_are_checked_before_selecting_an_address(self):
        calls = []

        class Resolver:
            cache = None

            def resolve(self, name, kind, **kwargs):
                calls.append((name, kind, kwargs["search"]))
                return _Answer(["8.8.8.8"] if kind == "A" else ["::1"])

        with patch.object(transport.dns.resolver, "Resolver", return_value=Resolver()):
            with self.assertRaises(ConnectorError) as error:
                transport._resolve_public("rag.example.com", time.monotonic() + 3)
        self.assertEqual(error.exception.code, "blocked_address")
        self.assertEqual(calls, [("rag.example.com.", "A", False), ("rag.example.com.", "AAAA", False)])

    def test_dns_timeout_is_not_retried_as_a_target_request(self):
        resolver = SimpleNamespace(cache=None, resolve=lambda *args, **kwargs: (_ for _ in ()).throw(dns.exception.Timeout()))
        with patch.object(transport.dns.resolver, "Resolver", return_value=resolver):
            with self.assertRaises(ConnectorError) as error:
                transport._resolve_public("rag.example.com", time.monotonic() + 3)
        self.assertEqual(error.exception.code, "timeout")

    def test_peer_mismatch_closes_connection_before_sending_credentials(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0)); server.listen(1); server.settimeout(3)
        server_address = server.getsockname()
        received = []

        def accept_once():
            try:
                client, _ = server.accept()
                with client:
                    client.settimeout(3)
                    received.append(client.recv(4096))
            finally:
                server.close()

        thread = threading.Thread(target=accept_once, daemon=True); thread.start()
        real_socket = socket.socket

        class ReboundSocket:
            def __init__(self, *_args):
                self.socket = real_socket(socket.AF_INET, socket.SOCK_STREAM)

            def settimeout(self, seconds): self.socket.settimeout(seconds)
            def connect(self, _address): self.socket.connect(server_address)
            def getpeername(self): return self.socket.getpeername()
            def close(self): self.socket.close()

        test_socket_module = SimpleNamespace(
            AF_INET=socket.AF_INET, AF_INET6=socket.AF_INET6, SOCK_STREAM=socket.SOCK_STREAM,
            timeout=socket.timeout, socket=ReboundSocket,
        )
        budget = Budget(Limits(max_calls=1, request_seconds=3, run_seconds=4))
        with patch.object(transport, "socket", test_socket_module), patch.object(transport, "_resolve_public", return_value=[ip_address("8.8.8.8")]):
            with self.assertRaises(ConnectorError) as error:
                PublicHTTPS().request("POST", "https://rag.example.com/query", bound_origin=("rag.example.com", 443), headers={"Authorization": "Bearer synthetic-token"}, body=b"{}", budget=budget)
        thread.join(4)
        self.assertFalse(thread.is_alive())
        self.assertEqual(error.exception.code, "blocked_address")
        self.assertEqual(received, [b""])
        self.assertNotIn("synthetic-token", str(error.exception))

    def test_redirect_and_different_host_do_not_forward_credentials(self):
        result = _Response(status=302, headers=[("Location", "https://other.example/collect")])
        requests = []

        class Connection:
            def __init__(self, *_args): pass
            def request(self, *args, **kwargs): requests.append((args, kwargs))
            def getresponse(self): return result
            def close(self): pass

        budget = Budget(Limits(max_calls=2))
        with patch.object(transport, "_resolve_public", return_value=[ip_address("8.8.8.8")]), patch.object(transport, "_PinnedHTTPSConnection", Connection):
            with self.assertRaises(ConnectorError) as error:
                PublicHTTPS().request("POST", "https://rag.example.com/query", bound_origin=("rag.example.com", 443), headers={"Authorization": "Bearer synthetic-token"}, body=b"{}", budget=budget)
            self.assertEqual(error.exception.code, "redirect_blocked")
            with self.assertRaises(ConnectorError) as error:
                PublicHTTPS().request("GET", "https://other.example/query", bound_origin=("rag.example.com", 443), headers={"Authorization": "Bearer synthetic-token"}, body=None, budget=budget)
        self.assertEqual(error.exception.code, "target_mismatch")
        self.assertEqual(len(requests), 1)
        self.assertEqual(budget.calls, 1)
        self.assertTrue(result.closed)

    def test_response_size_is_enforced_without_trusting_content_length(self):
        for headers, body in (([("Content-Length", "100")], b""), ([], b"x" * 9)):
            response = _Response(body=body, headers=headers)

            class Connection:
                def __init__(self, *_args): pass
                def request(self, *_args, **_kwargs): pass
                def getresponse(self): return response
                def close(self): pass

            with self.subTest(headers=headers), patch.object(transport, "_resolve_public", return_value=[ip_address("8.8.8.8")]), patch.object(transport, "_PinnedHTTPSConnection", Connection):
                with self.assertRaises(ConnectorError) as error:
                    PublicHTTPS().request("GET", "https://rag.example.com/query", bound_origin=("rag.example.com", 443), headers={}, body=None, budget=Budget(Limits(response_bytes=8)))
            self.assertEqual(error.exception.code, "response_too_large")
            self.assertTrue(response.closed)

    def test_invalid_limits_headers_and_call_budget_fail_closed(self):
        with self.assertRaises(ConnectorError): Limits(response_bytes=1024 * 1024 + 1)
        budget = Budget(Limits(max_calls=1))
        with self.assertRaises(ConnectorError):
            PublicHTTPS().request("GET", "https://rag.example.com/", bound_origin=("rag.example.com", 443), headers={"Host": "other"}, body=None, budget=budget)
        self.assertEqual(budget.calls, 0)
        budget.claim()
        with self.assertRaises(ConnectorError) as error: budget.claim()
        self.assertEqual(error.exception.code, "call_limit")

    def test_connection_disables_ambient_http_debug_output(self):
        with patch.object(http.client.HTTPConnection, "debuglevel", 1):
            connection = transport._PinnedHTTPSConnection("rag.example.com", ip_address("8.8.8.8"), time.monotonic() + 2)
            self.assertEqual(connection.debuglevel, 0)
            connection.close()

    def test_truncated_response_is_not_accepted_as_a_valid_short_body(self):
        response = _Response(body=b"{}", headers=[("Content-Length", "12")])

        class Connection:
            def __init__(self, *_args): pass
            def request(self, *_args, **_kwargs): pass
            def getresponse(self): return response
            def close(self): pass

        with patch.object(transport, "_resolve_public", return_value=[ip_address("8.8.8.8")]), patch.object(transport, "_PinnedHTTPSConnection", Connection):
            with self.assertRaises(ConnectorError) as error:
                PublicHTTPS().request("GET", "https://rag.example.com/query", bound_origin=("rag.example.com", 443), headers={}, body=None, budget=Budget(Limits()))
        self.assertEqual(error.exception.code, "invalid_response")

    def test_ambiguous_framing_and_compression_are_rejected(self):
        cases = (
            [("Content-Length", "2"), ("Content-Length", "2")],
            [("Content-Length", "2"), ("Transfer-Encoding", "chunked")],
            [("Content-Encoding", "gzip")],
            [("Content-Length", "9" * 21)],
        )
        for headers in cases:
            response = _Response(body=b"{}", headers=headers)

            class Connection:
                def __init__(self, *_args): pass
                def request(self, *_args, **_kwargs): pass
                def getresponse(self): return response
                def close(self): pass

            with self.subTest(headers=headers), patch.object(transport, "_resolve_public", return_value=[ip_address("8.8.8.8")]), patch.object(transport, "_PinnedHTTPSConnection", Connection):
                with self.assertRaises(ConnectorError) as error:
                    PublicHTTPS().request("GET", "https://rag.example.com/query", bound_origin=("rag.example.com", 443), headers={}, body=None, budget=Budget(Limits()))
            self.assertEqual(error.exception.code, "invalid_response")

    def test_deadline_reader_stops_after_total_deadline(self):
        client, peer = socket.socketpair()
        deadline = time.monotonic() + 0.15
        owner = transport._DeadlineSocket(client, deadline)
        reader = owner.makefile("rb")
        try:
            peer.sendall(b"x")
            self.assertEqual(reader.read1(1), b"x")
            time.sleep(0.2)
            with self.assertRaises(ConnectorError) as error: reader.read1(1)
            self.assertEqual(error.exception.code, "timeout")
        finally:
            reader.close(); owner.close(); peer.close()

    def test_connection_close_keeps_buffered_response_readable(self):
        client, peer = socket.socketpair()
        owner = transport._DeadlineSocket(client, time.monotonic() + 2)
        response = http.client.HTTPResponse(owner)
        try:
            peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
            response.begin()
            owner.close()
            self.assertEqual(response.read1(2), b"{}")
        finally:
            response.close(); owner.close(); peer.close()


if __name__ == "__main__":
    unittest.main()
