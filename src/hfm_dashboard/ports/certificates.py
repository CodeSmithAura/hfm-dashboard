"""Port: read one TLS certificate (read-only: a handshake, or a read of the machine certificate store)."""

from __future__ import annotations

from typing import Protocol

from hfm_dashboard.domain.certificates import CertificateObservation, CertificateTarget


class CertificateQueryError(Exception):
    """The certificate could not be read (endpoint unreachable, no TLS, ...). Message secret-free."""


class CertificateSource(Protocol):
    def fetch(self, target: CertificateTarget) -> CertificateObservation:
        """Read the certificate; raise ``CertificateQueryError`` when it cannot be read. An expired or
        untrusted certificate is still read and returned (``trusted`` False with the reason)."""
        ...
