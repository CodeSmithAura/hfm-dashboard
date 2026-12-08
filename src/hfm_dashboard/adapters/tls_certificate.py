"""Read TLS certificates (decision D37). Read-only: a TLS handshake, STARTTLS on the relay, or a read of
SQL Server's network settings and the machine certificate store over WinRM.

A certificate is first read with verification off, so an expired, self-signed or otherwise untrusted
certificate can still be shown with its dates. Where the environment verifies the endpoint, a second
handshake checks trust against the Windows certificate store (truststore); the host name is matched
by the domain (``host_matches``). Raw sockets: no proxy is ever used (D35). Error texts are fixed per
failure type; exception messages are never shown (they can carry host names).
"""

from __future__ import annotations

import base64
import json
import smtplib
import socket
import ssl
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import truststore
from cryptography import x509
from cryptography.x509.oid import ExtensionOID

from hfm_dashboard.adapters.winrm_runner import WinRMRunError, WinRMRunner
from hfm_dashboard.domain.certificates import CertificateObservation, CertificateTarget
from hfm_dashboard.ports.certificates import CertificateQueryError

_SQL_SCRIPT = """\
$ErrorActionPreference = 'Stop'
$instance = __INSTANCE__
$names = Get-ItemProperty -Path 'HKLM:\\SOFTWARE\\Microsoft\\Microsoft SQL Server\\Instance Names\\SQL'
$id = $names.$instance
if (-not $id) { ConvertTo-Json -InputObject ([pscustomobject]@{ found = $false }) -Compress; return }
$net = Get-ItemProperty -Path ('HKLM:\\SOFTWARE\\Microsoft\\Microsoft SQL Server\\' + $id + '\\MSSQLServer\\SuperSocketNetLib')
$thumb = ([string]$net.Certificate).Trim()
$raw = ''
if ($thumb) {
    $c = Get-Item -Path ('Cert:\\LocalMachine\\My\\' + $thumb) -ErrorAction SilentlyContinue
    if ($c) { $raw = [Convert]::ToBase64String($c.RawData) }
}
ConvertTo-Json -InputObject ([pscustomobject]@{ found = $true; configured = [bool]$thumb; raw = $raw }) -Compress
"""


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_sql_script(instance: str) -> str:
    return _SQL_SCRIPT.replace("__INSTANCE__", _ps_quote(instance))


def parse_der(der: bytes) -> CertificateObservation:
    """Certificate bytes -> observation (dates in UTC, subject / issuer as RFC 4514 strings, SANs)."""
    try:
        cert = x509.load_der_x509_certificate(der)
    except ValueError as exc:
        raise CertificateQueryError("certificate could not be parsed") from exc
    dns: tuple[str, ...] = ()
    ips: tuple[str, ...] = ()
    try:
        san = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value
        dns = tuple(san.get_values_for_type(x509.DNSName))
        ips = tuple(str(a) for a in san.get_values_for_type(x509.IPAddress))
    except x509.ExtensionNotFound:
        pass
    return CertificateObservation(
        not_before=cert.not_valid_before_utc, not_after=cert.not_valid_after_utc,
        subject=cert.subject.rfc4514_string(), issuer=cert.issuer.rfc4514_string(),
        dns_names=dns, ip_addresses=ips)


def parse_sql_output(output: str, instance: str) -> CertificateObservation:
    try:
        body = json.loads(output)
    except (TypeError, json.JSONDecodeError) as exc:
        raise CertificateQueryError("unexpected output from the SQL Server certificate query") from exc
    if not isinstance(body, dict) or not body.get("found"):
        raise CertificateQueryError(f"SQL Server instance {instance} not found on the host")
    if not body.get("configured"):
        return CertificateObservation(self_generated=True)
    raw = body.get("raw")
    if not isinstance(raw, str) or not raw:
        raise CertificateQueryError("the configured SQL Server certificate is not in the machine store")
    try:
        der = base64.b64decode(raw, validate=True)
    except ValueError as exc:
        raise CertificateQueryError("unexpected output from the SQL Server certificate query") from exc
    return parse_der(der)


def _server_name(host: str) -> str | None:
    """SNI name: None for an IP address (SNI must not carry one)."""
    try:
        socket.inet_pton(socket.AF_INET6 if ":" in host else socket.AF_INET, host)
        return None
    except OSError:
        return host


def describe(exc: BaseException) -> str:
    """Short, fixed reason (never the exception text)."""
    if isinstance(exc, socket.gaierror):
        return "host name could not be resolved"
    if isinstance(exc, ConnectionRefusedError):
        return "connection refused"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timed out"
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return "relay does not offer STARTTLS"
    if isinstance(exc, ssl.SSLError):
        return "TLS handshake failed (does the endpoint use TLS?)"
    if isinstance(exc, smtplib.SMTPException):
        return f"SMTP error ({type(exc).__name__})"
    return f"not reachable ({type(exc).__name__})"


def trust_reason(exc: ssl.SSLCertVerificationError) -> str:
    text = f"{getattr(exc, 'verify_message', '')} {exc}".lower()
    if "expired" in text:
        return "expired"
    if "self signed" in text or "self-signed" in text:
        return "self-signed"
    if "revok" in text:
        return "revoked"
    if "root" in text or "issuer" in text or "chain" in text or "trust" in text:
        return "issuer not trusted"
    return "verification failed"


def _no_verify_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def default_trust_context() -> ssl.SSLContext:
    ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False       # the host name is matched by the domain, so the reason is clear
    return ctx


class TlsCertificateSource:
    def __init__(
        self,
        timeout_seconds: float,
        winrm: WinRMRunner | None = None,
        trust_context: Callable[[], ssl.SSLContext] = default_trust_context,
        read_context: Callable[[], ssl.SSLContext] = _no_verify_context,
        smtp_factory: Callable[..., Any] = smtplib.SMTP,
    ) -> None:
        self._timeout = timeout_seconds
        self._winrm = winrm
        self._trust_context = trust_context
        self._read_context = read_context
        self._smtp_factory = smtp_factory

    def fetch(self, target: CertificateTarget) -> CertificateObservation:
        if target.kind == "sql_store":
            return self._sql(target)
        try:
            der = self._handshake(target, self._read_context())
        except CertificateQueryError:
            raise
        except Exception as exc:  # noqa: BLE001 - every failure means "could not read"
            raise CertificateQueryError(describe(exc)) from exc
        obs = parse_der(der)
        if not target.verify:
            return obs
        try:
            self._handshake(target, self._trust_context())
            return replace(obs, trusted=True)
        except ssl.SSLCertVerificationError as exc:
            return replace(obs, trusted=False, trust_error=trust_reason(exc))
        except Exception:  # noqa: BLE001 - read worked, trust check could not run: dates still count
            return replace(obs, trusted=None, trust_error="trust check could not run")

    def _handshake(self, target: CertificateTarget, ctx: ssl.SSLContext) -> bytes:
        if target.kind == "starttls":
            with self._smtp_factory(target.host, target.port, timeout=self._timeout) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ctx)
                der = smtp.sock.getpeercert(binary_form=True)
        else:
            with socket.create_connection((target.host, target.port), timeout=self._timeout) as raw:
                with ctx.wrap_socket(raw, server_hostname=_server_name(target.host)) as tls:
                    der = tls.getpeercert(binary_form=True)
        if not der:
            raise CertificateQueryError("the endpoint sent no certificate")
        return der

    def _sql(self, target: CertificateTarget) -> CertificateObservation:
        if self._winrm is None:
            raise CertificateQueryError("no WinRM access configured for the SQL Server certificate")
        try:
            output = self._winrm.run(target.host, build_sql_script(target.sql_instance))
        except WinRMRunError as exc:
            raise CertificateQueryError(str(exc)) from exc
        return parse_sql_output(output, target.sql_instance)
