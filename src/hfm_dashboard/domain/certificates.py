"""TLS certificate validity (Q66, decision D37). Pure: no I/O, no clock (``now`` is passed in).

Which certificates exist in an environment follows from environments.yaml, never from extra host
names: an endpoint is checked only where it uses TLS.

    load_balancer   load_balancer.url when https            one endpoint
    weblogic_admin  weblogic.admin_url when https           one endpoint
    managed_server  url_probes.scheme https                 each node's managed-server port (the
                                                            component's url_probe port)
    winrm           winrm.use_ssl                           each node's WinRM listener
    sql_server      always (TLS sits inside the TDS         read on the DB node over WinRM from the
                    pre-login, so it is read from the       SQL Server network settings and the
                    machine certificate store)              machine certificate store
    smtp_relay      notices.starttls                        STARTTLS; reported only (no component)

Status: more than ``degraded_if_expires_within_days`` left = Up; within = Degraded; expired =
``expired_status`` (per certificate overridable); not yet valid, not trusted or host name not on the
certificate = Down; could not be read = Unknown (as D26). Trust and host name are judged only where
the environment verifies certificates (``cert_validation`` / ``trust_server_certificate: false``):
a deliberately accepted self-signed NONPROD certificate is judged on its dates alone.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit

from hfm_dashboard.domain.environment import Environment
from hfm_dashboard.domain.evaluation import Evaluation
from hfm_dashboard.domain.rules import REPORT_ONLY_CERTIFICATES, Rules
from hfm_dashboard.domain.status import Status

Kind = Literal["tls", "starttls", "sql_store"]

LABEL = {
    "load_balancer": "Load balancer / OHS (user URL)",
    "weblogic_admin": "WebLogic Admin Server",
    "managed_server": "Managed servers",
    "winrm": "WinRM listeners",
    "sql_server": "SQL Server",
    "smtp_relay": "SMTP relay",
}


# --------------------------------------------------------------------------- what is checked

@dataclass(frozen=True, slots=True)
class CertificateTarget:
    """One certificate to read. ``scored_on`` lists the (component, node) cells it counts for."""

    certificate: str                 # load_balancer, weblogic_admin, ...
    kind: Kind
    host: str
    port: int
    verify: bool                     # judge trust and host name (the environment verifies this endpoint)
    scored_on: tuple[tuple[str, str], ...] = ()
    node: str = ""                   # node key for per-node certificates ("" for a shared endpoint)
    sql_instance: str = ""           # sql_store: instance name (MSSQLSERVER = default instance)

    @property
    def check(self) -> str:
        return f"certificate:{self.certificate}"


def _url_endpoint(url: str) -> tuple[str, int] | None:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return None
    return parts.hostname, parts.port or 443


def _instance(service_name: str) -> str:
    """Windows service name -> SQL Server instance name (MSSQLSERVER or MSSQL$NAME -> NAME)."""
    return service_name.split("$", 1)[1] if service_name.upper().startswith("MSSQL$") else service_name


def applicable(env: Environment, certificate: str) -> bool:
    """True when the endpoint uses TLS in this environment."""
    if certificate == "load_balancer":
        return env.load_balancer is not None and _url_endpoint(env.load_balancer.url) is not None
    if certificate == "weblogic_admin":
        return _url_endpoint(env.weblogic.admin_url) is not None
    if certificate == "managed_server":
        return env.url_probes.scheme == "https"
    if certificate == "winrm":
        return env.winrm.use_ssl
    if certificate == "sql_server":
        return True
    if certificate == "smtp_relay":
        return env.notices.starttls
    raise ValueError(f"unknown certificate {certificate!r}")


def plan(env: Environment, rules: Rules) -> list[CertificateTarget]:
    """Every certificate to read in this environment, each endpoint once, with the cells it counts for."""
    cells: dict[str, list[tuple[str, str]]] = {}
    probe_of: dict[str, str] = {}
    for cid, comp in rules.enabled_components().items():
        for ref in comp.checks:
            kind, _, arg = ref.partition(":")
            if kind == "url_probe":
                probe_of[cid] = arg
            if kind == "certificate" and applicable(env, arg):
                cells.setdefault(arg, []).extend((cid, n) for n in env.nodes_of(cid, rules))

    targets: list[CertificateTarget] = []
    if "load_balancer" in cells:
        host, port = _url_endpoint(env.load_balancer.url)  # type: ignore[union-attr, misc]
        targets.append(CertificateTarget("load_balancer", "tls", host, port, True, tuple(cells["load_balancer"])))
    if "weblogic_admin" in cells:
        host, port = _url_endpoint(env.weblogic.admin_url)  # type: ignore[misc]
        targets.append(CertificateTarget("weblogic_admin", "tls", host, port, env.weblogic.cert_validation,
                                         tuple(cells["weblogic_admin"])))
    if "managed_server" in cells:
        by_endpoint: dict[tuple[str, int], list[tuple[str, str]]] = {}
        for cid, node in cells["managed_server"]:
            port = env.ports[env.url_probes.probes[probe_of[cid]].port]
            by_endpoint.setdefault((node, port), []).append((cid, node))
        for (node, port), on in by_endpoint.items():
            targets.append(CertificateTarget("managed_server", "tls", env.nodes[node].host, port,
                                             env.url_probes.cert_validation, tuple(on), node=node))
    if "winrm" in cells:
        by_node: dict[str, list[tuple[str, str]]] = {}
        for cid, node in cells["winrm"]:
            by_node.setdefault(node, []).append((cid, node))
        for node, on in by_node.items():
            targets.append(CertificateTarget("winrm", "tls", env.nodes[node].host, env.winrm.port,
                                             env.winrm.cert_validation, tuple(on), node=node))
    if "sql_server" in cells:
        by_node = {}
        for cid, node in cells["sql_server"]:
            by_node.setdefault(node, []).append((cid, node))
        for node, on in by_node.items():
            cid = on[0][0]
            targets.append(CertificateTarget("sql_server", "sql_store", env.nodes[node].host,
                                             env.ports[env.sql.port], not env.sql.trust_server_certificate,
                                             tuple(on), node=node,
                                             sql_instance=_instance(env.service_name(cid, node))))
    if applicable(env, "smtp_relay"):
        targets.append(CertificateTarget("smtp_relay", "starttls", env.notices.smtp_relay, env.notices.smtp_port,
                                         True))
    return targets


def expected_certificate_checks(env: Environment, component_checks: tuple[str, ...]) -> tuple[str, ...]:
    """A component's checks minus the certificates that do not use TLS in this environment."""
    return tuple(c for c in component_checks
                 if not c.startswith("certificate:") or applicable(env, c.partition(":")[2]))


# --------------------------------------------------------------------------- what was read

@dataclass(frozen=True, slots=True)
class CertificateObservation:
    """A certificate as read from the endpoint. Times UTC.

    ``trusted`` is None when trust was not checked (the environment does not verify this endpoint, or
    it cannot be checked from the monitoring server: sql_server). ``self_generated`` marks a SQL
    Server running without a configured certificate (it makes a new one at every start).
    """

    not_before: datetime | None = None
    not_after: datetime | None = None
    subject: str = ""
    issuer: str = ""
    dns_names: tuple[str, ...] = ()
    ip_addresses: tuple[str, ...] = ()
    trusted: bool | None = None
    trust_error: str = ""            # short reason when not trusted
    self_generated: bool = False


def host_matches(host: str, obs: CertificateObservation) -> bool:
    """RFC 6125 style: SAN DNS names (one left-most wildcard label), SAN IPs; CN only without SANs."""
    host = host.rstrip(".").lower()
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return any(_same_ip(ip, a) for a in obs.ip_addresses)
    names = obs.dns_names or _cn(obs.subject)
    return any(_dns_match(host, n.rstrip(".").lower()) for n in names)


def _same_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, text: str) -> bool:
    try:
        return ipaddress.ip_address(text) == ip
    except ValueError:
        return False


def _cn(subject: str) -> tuple[str, ...]:
    return tuple(part.split("=", 1)[1] for part in subject.split(",") if part.strip().upper().startswith("CN="))


def _dns_match(host: str, pattern: str) -> bool:
    if pattern.startswith("*."):
        suffix = pattern[1:]                               # ".example.test"
        head = host[: -len(suffix)] if host.endswith(suffix) else ""
        return bool(head) and "." not in head
    return host == pattern


def evaluate_certificate(target: CertificateTarget, obs: CertificateObservation, rules: Rules,
                         now: datetime) -> Evaluation:
    rule = rules.checks.certificate
    if obs.self_generated:
        return Evaluation(Status.UP, "self-generated certificate (SQL Server makes a new one at every start)")
    if obs.not_after is None:
        return Evaluation(Status.UNKNOWN, "certificate dates could not be read")
    expiry = obs.not_after.strftime("%Y-%m-%d")
    if obs.not_before is not None and now < obs.not_before:
        return Evaluation(Status.DOWN, f"not valid before {obs.not_before.strftime('%Y-%m-%d')}")
    if now >= obs.not_after:
        status = Status(rule.expired_status_of(target.certificate))
        return Evaluation(status, f"expired on {expiry}")
    if target.verify:
        if not host_matches(target.host, obs):
            return Evaluation(Status.DOWN, f"host name not on the certificate (expires {expiry})")
        if obs.trusted is False:
            reason = f": {obs.trust_error}" if obs.trust_error else ""
            return Evaluation(Status.DOWN, f"not trusted by the monitoring server{reason} (expires {expiry})")
    left = days_left(obs.not_after, now)
    if obs.not_after - now <= timedelta(days=rule.degraded_if_expires_within_days):
        return Evaluation(Status.DEGRADED, f"expires on {expiry} ({left} day(s) left, warning at "
                                           f"{rule.degraded_if_expires_within_days})")
    note = "" if target.verify else "; trust not checked (accepted in environments.yaml)"
    return Evaluation(Status.UP, f"valid until {expiry} ({left} days left){note}")


def days_left(not_after: datetime, now: datetime) -> int:
    """Whole days until expiry (0 on the last day, negative once expired)."""
    return (not_after - now) // timedelta(days=1)


# --------------------------------------------------------------------------- reported

@dataclass(frozen=True, slots=True)
class CertificateReport:
    """One certificate as shown on the dashboard and used for certificate notices."""

    certificate: str
    label: str
    status: Status
    detail: str
    node: str = ""                     # per-node certificates: the node ("" = shared endpoint)
    port: int = 0
    not_after: datetime | None = None
    days_left: int | None = None
    subject: str = ""
    issuer: str = ""
    checked_at: datetime | None = None  # UTC time the certificate was last read
    scored: bool = True
    scored_on: tuple[tuple[str, str], ...] = field(default=())


def report(target: CertificateTarget, obs: CertificateObservation | None, evaluation: Evaluation,
           checked_at: datetime | None, now: datetime) -> CertificateReport:
    return CertificateReport(
        certificate=target.certificate, label=LABEL[target.certificate], status=evaluation.status,
        detail=evaluation.detail, node=target.node, port=target.port,
        not_after=obs.not_after if obs else None,
        days_left=days_left(obs.not_after, now) if obs and obs.not_after and not obs.self_generated else None,
        subject=obs.subject if obs else "", issuer=obs.issuer if obs else "", checked_at=checked_at,
        scored=target.certificate not in REPORT_ONLY_CERTIFICATES, scored_on=target.scored_on)
