"""Certificate reading against a local TLS test server, STARTTLS and SQL Server store parsing (D37).

Certificates are generated in the tests (invented *.example.test names). The server listens on the
loopback interface only.
"""

from __future__ import annotations

import base64
import json
import smtplib
import socket
import ssl
import threading
from datetime import UTC, datetime

import pytest

from hfm_dashboard.adapters.tls_certificate import (
    TlsCertificateSource,
    build_sql_script,
    describe,
    parse_der,
    parse_sql_output,
    trust_reason,
)
from hfm_dashboard.adapters.winrm_runner import WinRMRunError
from hfm_dashboard.domain.certificates import CertificateTarget
from hfm_dashboard.ports.certificates import CertificateQueryError
from tests.cert_helpers import make_ca, make_cert


class TlsServer:
    """Accepts connections on 127.0.0.1 and completes a TLS handshake with the given certificate."""

    def __init__(self, tmp_path, issued, tls: bool = True):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.ctx = None
        if tls:
            cert, key = tmp_path / "server.pem", tmp_path / "server.key"
            cert.write_bytes(issued.pem)
            key.write_bytes(issued.key_pem)
            self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.ctx.load_cert_chain(cert, key)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                conn.settimeout(5)
                if self.ctx is None:
                    conn.sendall(b"220 not tls\r\n")
                    conn.recv(1024)
                else:
                    with self.ctx.wrap_socket(conn, server_side=True) as tls:
                        tls.recv(1)
            except (OSError, ssl.SSLError):
                pass
            finally:
                conn.close()

    def close(self):
        self.sock.close()


@pytest.fixture
def ca():
    return make_ca()


def trusting(ca):
    def factory():
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.load_verify_locations(cadata=ca.pem.decode())
        return ctx
    return factory


def trusting_nothing():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    return ctx


def target(port, verify=True, kind="tls", host="127.0.0.1", **kw):
    return CertificateTarget("load_balancer", kind, host, port, verify, **kw)


class TestHandshake:
    def test_reads_and_trusts(self, tmp_path, ca):
        leaf = make_cert(("lb.example.test",), issuer=ca, not_before=datetime(2026, 1, 1),
                         not_after=datetime(2027, 1, 1))
        server = TlsServer(tmp_path, leaf)
        try:
            o = TlsCertificateSource(5, trust_context=trusting(ca)).fetch(target(server.port))
        finally:
            server.close()
        assert o.trusted is True and o.dns_names == ("lb.example.test",)
        assert o.not_after == datetime(2027, 1, 1, tzinfo=UTC) and o.not_before == datetime(2026, 1, 1, tzinfo=UTC)
        assert "CN=lb.example.test" in o.subject and "Example Test Root CA" in o.issuer

    def test_untrusted_certificate_still_read(self, tmp_path):
        server = TlsServer(tmp_path, make_cert(("lb.example.test",)))
        try:
            o = TlsCertificateSource(5, trust_context=trusting_nothing).fetch(target(server.port))
        finally:
            server.close()
        assert o.trusted is False and o.trust_error and o.not_after is not None

    def test_expired_certificate_still_read(self, tmp_path, ca):
        leaf = make_cert(("lb.example.test",), issuer=ca, not_before=datetime(2025, 1, 1),
                         not_after=datetime(2025, 6, 1))
        server = TlsServer(tmp_path, leaf)
        try:
            o = TlsCertificateSource(5, trust_context=trusting(ca)).fetch(target(server.port))
        finally:
            server.close()
        assert o.not_after == datetime(2025, 6, 1, tzinfo=UTC) and o.trusted is False and o.trust_error == "expired"

    def test_no_trust_check_when_not_verified(self, tmp_path):
        server = TlsServer(tmp_path, make_cert())
        calls = []

        def never():
            calls.append(1)
            raise AssertionError("trust must not be checked")
        try:
            o = TlsCertificateSource(5, trust_context=never).fetch(target(server.port, verify=False))
        finally:
            server.close()
        assert o.trusted is None and not calls

    def test_refused(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        # Windows retries a refused connection for about 2 s, so the timeout must be longer
        with pytest.raises(CertificateQueryError, match="connection refused"):
            TlsCertificateSource(10).fetch(target(port))

    def test_not_tls(self, tmp_path):
        server = TlsServer(tmp_path, None, tls=False)
        try:
            with pytest.raises(CertificateQueryError, match="TLS handshake failed"):
                TlsCertificateSource(2).fetch(target(server.port, verify=False))
        finally:
            server.close()


class FakeSmtp:
    def __init__(self, der, fail=None):
        self.der, self.fail, self.calls = der, fail, []

    def __call__(self, host, port, timeout):
        self.calls.append((host, port, timeout))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ehlo(self):
        pass

    def starttls(self, context):
        if self.fail:
            raise self.fail
        self.sock = type("S", (), {"getpeercert": lambda _s, binary_form: self.der})()


class TestStartTls:
    def test_reads_relay_certificate(self):
        leaf = make_cert(("smtp-relay.example.test",))
        smtp = FakeSmtp(leaf.der)
        src = TlsCertificateSource(5, smtp_factory=smtp, trust_context=trusting_nothing)
        o = src.fetch(target(8443, kind="starttls", host="smtp-relay.example.test"))
        assert o.dns_names == ("smtp-relay.example.test",) and smtp.calls[0] == ("smtp-relay.example.test", 8443, 5)

    def test_relay_without_starttls(self):
        smtp = FakeSmtp(b"", fail=smtplib.SMTPNotSupportedError("no"))
        with pytest.raises(CertificateQueryError, match="does not offer STARTTLS"):
            TlsCertificateSource(5, smtp_factory=smtp).fetch(target(8443, kind="starttls", verify=False))


class FakeRunner:
    def __init__(self, output="", error=None):
        self.output, self.error, self.calls = output, error, []

    def run(self, host, script):
        self.calls.append((host, script))
        if self.error:
            raise WinRMRunError(self.error)
        return self.output


def sql_target(instance="MSSQLSERVER"):
    return CertificateTarget("sql_server", "sql_store", "db-node-01.example.test", 8443, True,
                             (("sql_server", "db_node_01"),), node="db_node_01", sql_instance=instance)


class TestSqlServerStore:
    def test_configured_certificate(self):
        leaf = make_cert(("db-node-01.example.test",))
        runner = FakeRunner(json.dumps({"found": True, "configured": True,
                                        "raw": base64.b64encode(leaf.der).decode()}))
        o = TlsCertificateSource(5, winrm=runner).fetch(sql_target())
        assert o.dns_names == ("db-node-01.example.test",) and o.trusted is None
        assert runner.calls[0][0] == "db-node-01.example.test"

    def test_self_generated(self):
        o = parse_sql_output(json.dumps({"found": True, "configured": False, "raw": ""}), "MSSQLSERVER")
        assert o.self_generated

    @pytest.mark.parametrize("output, match", [
        ("not json", "unexpected output"),
        (json.dumps({"found": False}), "instance MSSQLSERVER not found"),
        (json.dumps({"found": True, "configured": True, "raw": ""}), "not in the machine store"),
        (json.dumps({"found": True, "configured": True, "raw": "@@@"}), "unexpected output"),
    ])
    def test_bad_outputs(self, output, match):
        with pytest.raises(CertificateQueryError, match=match):
            parse_sql_output(output, "MSSQLSERVER")

    def test_winrm_failure(self):
        with pytest.raises(CertificateQueryError, match="WinRM timed out"):
            TlsCertificateSource(5, winrm=FakeRunner(error="WinRM timed out")).fetch(sql_target())

    def test_no_winrm(self):
        with pytest.raises(CertificateQueryError, match="no WinRM"):
            TlsCertificateSource(5).fetch(sql_target())

    def test_script_is_read_only_and_quotes_instance(self):
        script = build_sql_script("EPM'X")
        assert "$instance = 'EPM''X'" in script
        assert "Get-ItemProperty" in script and "Cert:\\LocalMachine\\My\\" in script
        for verb in ("Set-", "New-", "Remove-", "Restart-", "Stop-", "Start-"):
            assert verb not in script


def test_parse_der_rejects_garbage():
    with pytest.raises(CertificateQueryError, match="could not be parsed"):
        parse_der(b"not a certificate")


def test_parse_der_ip_san():
    o = parse_der(make_cert(("web-node-01.example.test",), ips=("192.0.2.10",)).der)
    assert o.ip_addresses == ("192.0.2.10",)


@pytest.mark.parametrize("exc, text", [
    (socket.gaierror(), "could not be resolved"),
    (ConnectionRefusedError(), "connection refused"),
    (TimeoutError(), "timed out"),
    (ssl.SSLError(), "TLS handshake failed"),
    (OSError(), "not reachable (OSError)"),
])
def test_describe_never_uses_exception_text(exc, text):
    assert text in describe(exc)


@pytest.mark.parametrize("message, reason", [
    ("certificate has expired", "expired"),
    ("self signed certificate", "self-signed"),
    ("unable to get local issuer certificate", "issuer not trusted"),
    ("A certificate chain processed, but terminated in a root certificate which is not trusted", "issuer not trusted"),
    ("something else", "verification failed"),
])
def test_trust_reason(message, reason):
    assert trust_reason(ssl.SSLCertVerificationError(message)) == reason



def test_windows_trust_store_rejects_self_signed(tmp_path):
    """The real trust check (truststore, the machine's certificate store) on a self-signed test certificate."""
    from hfm_dashboard.adapters.tls_certificate import default_trust_context
    assert default_trust_context().check_hostname is False
    server = TlsServer(tmp_path, make_cert(("lb.example.test",)))
    try:
        o = TlsCertificateSource(10).fetch(target(server.port))
    finally:
        server.close()
    assert o.trusted is False and o.trust_error in ("self-signed", "issuer not trusted", "verification failed")
