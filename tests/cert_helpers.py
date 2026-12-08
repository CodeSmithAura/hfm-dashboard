"""Certificates generated for tests (invented *.example.test names, never real identifiers)."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from datetime import datetime, timedelta

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


@dataclass
class Issued:
    cert: x509.Certificate
    key: ec.EllipticCurvePrivateKey

    @property
    def der(self) -> bytes:
        return self.cert.public_bytes(serialization.Encoding.DER)

    @property
    def pem(self) -> bytes:
        return self.cert.public_bytes(serialization.Encoding.PEM)

    @property
    def key_pem(self) -> bytes:
        return self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption())


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Example Test")])


def make_ca(cn: str = "Example Test Root CA", not_before: datetime | None = None,
            days: int = 3650) -> Issued:
    key = ec.generate_private_key(ec.SECP256R1())
    start = not_before or datetime(2026, 1, 1, tzinfo=None)
    cert = (x509.CertificateBuilder().subject_name(_name(cn)).issuer_name(_name(cn))
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(start).not_valid_after(start + timedelta(days=days))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    return Issued(cert, key)


def make_cert(dns: tuple[str, ...] = ("web-node-01.example.test",), not_before: datetime | None = None,
              not_after: datetime | None = None, issuer: Issued | None = None, ips: tuple[str, ...] = (),
              cn: str | None = None, san: bool = True) -> Issued:
    """Leaf certificate; self-signed when ``issuer`` is None. Naive datetimes are UTC."""
    key = ec.generate_private_key(ec.SECP256R1())
    start = not_before or datetime(2026, 1, 1)
    end = not_after or start + timedelta(days=365)
    subject = _name(cn or (dns[0] if dns else "no-name.example.test"))
    b = (x509.CertificateBuilder().subject_name(subject)
         .issuer_name(issuer.cert.subject if issuer else subject)
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(start.replace(tzinfo=None)).not_valid_after(end.replace(tzinfo=None)))
    if san and (dns or ips):
        names: list[x509.GeneralName] = [x509.DNSName(d) for d in dns]
        names += [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]
        b = b.add_extension(x509.SubjectAlternativeName(names), critical=False)
    cert = b.sign(issuer.key if issuer else key, hashes.SHA256())
    return Issued(cert, key)
