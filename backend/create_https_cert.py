"""Create a local CA and server certificate for the supplied LAN hostname or IP."""

import argparse
import ipaddress
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

BASE = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("PHOTO_ALBUM_DATA", BASE / "data")).resolve()


def private_key_bytes(key):
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def main():
    parser = argparse.ArgumentParser(
        description="Create a local HTTPS certificate for your server address."
    )
    parser.add_argument(
        "--host", required=True, help="LAN IP address or hostname used by the phone"
    )
    args = parser.parse_args()
    host = args.host.strip()
    try:
        host_entry = x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        if not host or "/" in host or ":" in host or " " in host:
            parser.error("Use a hostname or IP address, not a URL")
        host_entry = x509.DNSName(host)
    folder = DATA / "tls"
    folder.mkdir(parents=True, exist_ok=True)
    ca_key_path, ca_cert_path = folder / "local-ca.key", folder / "local-ca.crt"
    if ca_key_path.exists() != ca_cert_path.exists():
        raise RuntimeError(
            "The local CA is incomplete. Restore both CA files before continuing."
        )
    now = datetime.now(timezone.utc)
    if ca_key_path.exists():
        ca_key = serialization.load_pem_private_key(
            ca_key_path.read_bytes(), password=None
        )
        ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
    else:
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        subject = x509.Name(
            [x509.NameAttribute(NameOID.COMMON_NAME, "Photo Library Local CA")]
        )
        ca_cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .sign(ca_key, hashes.SHA256())
        )
        ca_key_path.write_bytes(private_key_bytes(ca_key))
        ca_cert_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
        try:
            os.chmod(ca_key_path, 0o600)
        except OSError:
            pass
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    names = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    if host_entry not in names:
        names.append(host_entry)
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
        .issuer_name(ca_cert.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    (folder / "server.key").write_bytes(private_key_bytes(server_key))
    (folder / "server.crt").write_bytes(
        server_cert.public_bytes(serialization.Encoding.PEM)
    )
    try:
        os.chmod(folder / "server.key", 0o600)
    except OSError:
        pass
    print(f"Created server certificate for {host}.")
    print(
        f"Install and trust only the CA certificate on your personal phone: {ca_cert_path}"
    )
    print(
        "Keep local-ca.key and server.key private; never copy them to the phone or share them."
    )


if __name__ == "__main__":
    main()
