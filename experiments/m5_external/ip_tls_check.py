"""Pinned Caddy manual IP-certificate handshake on an isolated local test port.

The address is only a certificate identity; the test connection is forced to
127.0.0.1, and never contacts the public address. Private test CA, not issuance.
"""

from datetime import datetime,timedelta,timezone
import http.client
import ipaddress
import json
from pathlib import Path
import socket
import ssl
import subprocess
import time
import secrets

from cryptography import x509
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def main():
    root=Path('/lab')/('ip-tls-'+secrets.token_hex(8));root.mkdir(exist_ok=False)
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'M5 local IP fixture')]);now=datetime.now(timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('1.1.1.1'))]),critical=False)
        .add_extension(x509.BasicConstraints(ca=True,path_length=None),critical=True).sign(key,hashes.SHA256()))
    (root/'cert.pem').write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (root/'key.pem').write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    (root/'key.pem').chmod(0o400)
    (root/'Caddyfile').write_text('''{
 admin off
 auto_https off
 default_sni 1.1.1.1
 log {
  output discard
 }
}
https://1.1.1.1:19443 {
 tls CERTIFICATE_PATH/cert.pem CERTIFICATE_PATH/key.pem
 respond "M5 local IP certificate handshake"
}
https://:19443 {
 tls CERTIFICATE_PATH/cert.pem CERTIFICATE_PATH/key.pem
 respond 404
}
'''.replace('CERTIFICATE_PATH',str(root)))
    container='redrag-m5-ip-tls-check'
    subprocess.run(['docker','run','-d','--rm','--network','host','--name',container,'-v','redrag-m5-lab:/lab',
        'caddy@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0',
        'caddy','run','--config',str(root/'Caddyfile')],check=True,capture_output=True)
    try:
        deadline=time.monotonic()+10
        while True:
            conn=http.client.HTTPSConnection('1.1.1.1',19443,context=ssl.create_default_context(cafile=str(root/'cert.pem')),timeout=2)
            conn._create_connection=lambda address,timeout,source_address=None:socket.create_connection(('127.0.0.1',19443),timeout)
            try:
                conn.request('GET','/');response=conn.getresponse();body=response.read()
                if response.status!=200 or body!=b'M5 local IP certificate handshake':raise RuntimeError('ip_tls_response_invalid')
                break
            except ConnectionRefusedError:
                if time.monotonic()>deadline:raise
                time.sleep(.2)
            finally:conn.close()
        wrong=http.client.HTTPSConnection('2.2.2.2',19443,context=ssl.create_default_context(cafile=str(root/'cert.pem')),timeout=2)
        wrong._create_connection=lambda address,timeout,source_address=None:socket.create_connection(('127.0.0.1',19443),timeout)
        rejected=False
        try:wrong.request('GET','/')
        except ssl.SSLCertVerificationError:rejected=True
        finally:wrong.close()
        if not rejected:raise RuntimeError('wrong_ip_certificate_not_rejected')
        wrong_host=http.client.HTTPSConnection('1.1.1.1',19443,context=ssl.create_default_context(cafile=str(root/'cert.pem')),timeout=2)
        wrong_host._create_connection=lambda address,timeout,source_address=None:socket.create_connection(('127.0.0.1',19443),timeout)
        try:
            wrong_host.request('GET','/',headers={'Host':'evil.example'});denied=wrong_host.getresponse()
            reached=b'M5 local IP certificate handshake' in denied.read()
            print(json.dumps({'wrong_host_status':denied.status,'protected_body_reached':reached}),flush=True)
            if denied.status!=404 or reached:raise RuntimeError('wrong_host_route_reached')
        finally:wrong_host.close()
        result={'format':'m5-local-ip-tls-1','pinned_caddy_manual_ip_certificate':True,'verified_ip_san':True,'wire_destination':'127.0.0.1',
            'wrong_ip_san_rejected':rejected,'wrong_host_route_rejected':True,
            'trusted_public_ca':False,'actual_model_calls':0,'limits':['private local test CA; not ACME issuance','not AWS deployment']}
        (root/'result.json').write_text(json.dumps(result,indent=2));Path('/lab/ip-tls-latest-result.json').write_text(json.dumps(result,indent=2));print(json.dumps(result))
    finally:subprocess.run(['docker','stop',container],capture_output=True,timeout=15)


if __name__=='__main__':main()
