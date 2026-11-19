"""Local authentication fixture using the reference RAG application's identity handler."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
from threading import Thread

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from experiments.m1_validation.direct_app import DirectHandler, DirectServer


MAPPING = {
    "question": ["question"], "answer": ["answer"],
    "subject": ["principal", "subject"], "tenant": ["principal", "tenant"],
}


class IdentityHandler(DirectHandler):
    def do_GET(self):
        self.server.requests.append((self.path, self.headers.get("Authorization") is not None))
        if self.path == "/whoami" and self.server.public_identity and not self.headers.get("Authorization"):
            self._send(200, {"principal": {"subject": "subject-a", "tenant": "tenant-a"}})
            return
        super().do_GET()

    def do_POST(self):
        self.server.requests.append(("unexpected_post", False))
        self._send(405, {})


@contextmanager
def identity_app(handler=IdentityHandler):
    with TemporaryDirectory() as directory, DirectServer(("127.0.0.1", 0), handler) as server:
        private_key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "RedRAG local test app")])
        now = datetime.now(timezone.utc)
        certificate = (
            x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(private_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .sign(private_key, hashes.SHA256())
        )
        server.certificate = certificate.public_bytes(serialization.Encoding.PEM)
        server.certificate_path = Path(directory, "app-cert.pem")
        key_path = Path(directory, "app-private.key")
        server.certificate_path.write_bytes(server.certificate)
        key_path.write_bytes(private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(server.certificate_path, key_path)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        server.challenge = ""
        server.public_identity = False
        server.requests = []
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server, f"https://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join(timeout=5)
