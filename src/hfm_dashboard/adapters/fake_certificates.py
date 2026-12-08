"""In-memory fake of the certificate port, for tests and offline runs."""

from __future__ import annotations

from hfm_dashboard.domain.certificates import CertificateObservation, CertificateTarget
from hfm_dashboard.ports.certificates import CertificateQueryError


class FakeCertificateSource:
    """``certificates[(certificate, host)]`` = observation; ``failures[(certificate, host)]`` = reason.
    Anything not listed returns ``default`` (or fails with "no certificate" when ``default`` is None)."""

    def __init__(self, certificates=None, failures=None, default: CertificateObservation | None = None) -> None:
        self.certificates: dict[tuple[str, str], CertificateObservation] = dict(certificates or {})
        self.failures: dict[tuple[str, str], str] = dict(failures or {})
        self.default = default
        self.calls: list[CertificateTarget] = []

    def fetch(self, target: CertificateTarget) -> CertificateObservation:
        self.calls.append(target)
        key = (target.certificate, target.host)
        if key in self.failures:
            raise CertificateQueryError(self.failures[key])
        if key in self.certificates:
            return self.certificates[key]
        if self.default is None:
            raise CertificateQueryError("no certificate")
        return self.default
