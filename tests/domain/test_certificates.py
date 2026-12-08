"""Certificate targets per environment, host-name matching and evaluation (D37, Q66)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from hfm_dashboard.config.environment_loader import parse_environments
from hfm_dashboard.domain.certificates import (
    CertificateObservation,
    CertificateTarget,
    applicable,
    days_left,
    evaluate_certificate,
    expected_certificate_checks,
    host_matches,
    plan,
    report,
)
from hfm_dashboard.domain.rules import Rules
from hfm_dashboard.domain.snapshot import expected_checks
from hfm_dashboard.domain.status import Status
from tests.conftest import FILLED, T0

U, G, D, X = Status.UP, Status.DEGRADED, Status.DOWN, Status.UNKNOWN


@pytest.fixture(scope="module")
def envs(repo_rules):
    return parse_environments(FILLED, repo_rules).environments


def https_everywhere(env):
    return env.model_copy(update={"url_probes": env.url_probes.model_copy(update={"scheme": "https"}),
                                  "winrm": env.winrm.model_copy(update={"use_ssl": True})})


def target(certificate="load_balancer", host="lb.example.test", verify=True) -> CertificateTarget:
    return CertificateTarget(certificate, "tls", host, 443, verify, (("ohs_load_balancer", "web_node_01"),))


def obs(days: float = 200, host: str = "lb.example.test", trusted: bool | None = True, **kw) -> CertificateObservation:
    return CertificateObservation(not_before=T0 - timedelta(days=100), not_after=T0 + timedelta(days=days),
                                  subject=f"CN={host},O=Example Test", issuer="CN=Example Test Root CA",
                                  dns_names=(host,), trusted=trusted, **kw)


class TestApplicable:
    def test_prod_template(self, envs):
        env = envs["PROD"]
        assert [applicable(env, c) for c in ("load_balancer", "weblogic_admin", "managed_server", "winrm",
                                             "sql_server", "smtp_relay")] == [True, True, False, False, True, True]

    def test_nonprod_has_no_load_balancer(self, envs):
        assert not applicable(envs["NONPROD"], "load_balancer")

    def test_http_urls_have_no_certificate(self, envs):
        env = envs["PROD"]
        env = env.model_copy(update={"weblogic": env.weblogic.model_copy(update={"admin_url": "http://wls.example.test:8443"}),
                                     "load_balancer": env.load_balancer.model_copy(update={"url": "http://lb.example.test"}),
                                     "notices": env.notices.model_copy(update={"starttls": False})})
        assert not any(applicable(env, c) for c in ("load_balancer", "weblogic_admin", "smtp_relay"))

    def test_unknown_certificate(self, envs):
        with pytest.raises(ValueError):
            applicable(envs["PROD"], "nonsense")


class TestPlan:
    def test_prod_targets(self, envs, repo_rules):
        targets = {t.certificate: t for t in plan(envs["PROD"], repo_rules)}
        assert set(targets) == {"load_balancer", "weblogic_admin", "sql_server", "smtp_relay"}
        lb = targets["load_balancer"]
        assert (lb.kind, lb.host, lb.port, lb.verify) == ("tls", "lb.example.test", 443, True)
        assert lb.scored_on == (("ohs_load_balancer", "web_node_01"), ("ohs_load_balancer", "web_node_02"))
        assert targets["weblogic_admin"].scored_on == (("admin_server", "web_node_01"),)
        sql = targets["sql_server"]
        assert (sql.kind, sql.host, sql.node, sql.sql_instance, sql.verify) == (
            "sql_store", "db-node-01.example.test", "db_node_01", "MSSQLSERVER", True)
        assert sql.scored_on == (("sql_server", "db_node_01"),)
        relay = targets["smtp_relay"]
        assert (relay.kind, relay.host, relay.port, relay.scored_on) == ("starttls", "smtp-relay.example.test", 8443, ())

    def test_one_read_per_endpoint_with_every_cell(self, envs, repo_rules):
        targets = plan(https_everywhere(envs["PROD"]), repo_rules)
        managed = [t for t in targets if t.certificate == "managed_server"]
        # all three managed servers use the same (invented) port, so one read per web node
        assert [t.node for t in managed] == ["web_node_01", "web_node_02"]
        assert {c for c, _ in managed[0].scored_on} == {"shared_services", "hfm_web", "fr_web"}
        winrm = [t for t in targets if t.certificate == "winrm"]
        assert len(winrm) == 6 and all(len({n for _, n in t.scored_on}) == 1 for t in winrm)

    def test_trust_follows_environment_settings(self, envs, repo_rules):
        env = envs["NONPROD"]
        env = env.model_copy(update={"sql": env.sql.model_copy(update={"trust_server_certificate": True}),
                                     "weblogic": env.weblogic.model_copy(update={"cert_validation": False})})
        targets = {t.certificate: t for t in plan(env, repo_rules)}
        assert not targets["sql_server"].verify and not targets["weblogic_admin"].verify

    def test_named_instance(self, envs, repo_rules):
        env = envs["NONPROD"]
        services = {**env.services, "sql_server": {"db_node_01": "MSSQL$EPM"}}
        targets = {t.certificate: t for t in plan(env.model_copy(update={"services": services}), repo_rules)}
        assert targets["sql_server"].sql_instance == "EPM"


class TestExpectedChecks:
    def test_only_tls_endpoints_expected(self, envs, repo_rules):
        exp = expected_checks(envs["NONPROD"], repo_rules)
        assert "certificate:sql_server" in exp[("sql_server", "db_node_01")]
        assert "certificate:winrm" not in exp[("sql_server", "db_node_01")]
        assert not any(c.startswith("certificate:load_balancer") for c in exp[("ohs_load_balancer", "web_node_01")])
        assert "certificate:weblogic_admin" in exp[("admin_server", "web_node_01")]

    def test_left_out_without_certificate_source(self, envs, repo_rules):
        exp = expected_checks(envs["PROD"], repo_rules, certificates=False)
        assert not any(c.startswith("certificate:") for checks in exp.values() for c in checks)

    def test_helper_keeps_other_checks(self, envs):
        checks = ("windows_service", "certificate:winrm", "certificate:sql_server")
        assert expected_certificate_checks(envs["PROD"], checks) == ("windows_service", "certificate:sql_server")


class TestHostMatches:
    @pytest.mark.parametrize("host, names, ok", [
        ("lb.example.test", ("lb.example.test",), True),
        ("LB.Example.Test.", ("lb.example.test",), True),
        ("lb.example.test", ("*.example.test",), True),
        ("a.b.example.test", ("*.example.test",), False),     # wildcard covers one label only
        ("example.test", ("*.example.test",), False),
        ("lb.example.test", ("other.example.test",), False),
    ])
    def test_dns(self, host, names, ok):
        assert host_matches(host, CertificateObservation(dns_names=names)) is ok

    def test_ip_needs_ip_san(self):
        assert host_matches("192.0.2.10", CertificateObservation(ip_addresses=("192.0.2.10",)))
        assert not host_matches("192.0.2.10", CertificateObservation(dns_names=("192.0.2.10",)))

    def test_common_name_only_without_san(self):
        assert host_matches("lb.example.test", CertificateObservation(subject="CN=lb.example.test,O=Example Test"))
        assert not host_matches("lb.example.test", CertificateObservation(
            subject="CN=lb.example.test", dns_names=("other.example.test",)))


class TestEvaluate:
    def test_valid(self, repo_rules):
        ev = evaluate_certificate(target(), obs(200), repo_rules, T0)
        assert ev.status is U and "200 days left" in ev.detail

    @pytest.mark.parametrize("days, status", [(31, U), (30, G), (1, G), (0.5, G)])
    def test_warning_window_from_rules(self, repo_rules, days, status):
        assert repo_rules.checks.certificate.degraded_if_expires_within_days == 30   # CONFIRMED Q66
        assert evaluate_certificate(target(), obs(days), repo_rules, T0).status is status

    def test_window_read_from_rules(self, rules_dict):
        rules_dict["checks"]["certificate"]["degraded_if_expires_within_days"] = 60
        rules_dict["notices"]["certificate_near_expiry_days"] = 7
        assert evaluate_certificate(target(), obs(45), Rules.model_validate(rules_dict), T0).status is G

    def test_expired_is_down(self, repo_rules):
        ev = evaluate_certificate(target(), obs(-1), repo_rules, T0)
        assert ev.status is D and ev.detail.startswith("expired on")

    def test_expired_status_and_override_from_rules(self, rules_dict):
        rules_dict["checks"]["certificate"]["expired_status"] = "degraded"
        rules_dict["checks"]["certificate"]["expired_status_overrides"] = {"load_balancer": "down"}
        rules = Rules.model_validate(rules_dict)
        assert evaluate_certificate(target("sql_server"), obs(-1), rules, T0).status is G
        assert evaluate_certificate(target("load_balancer"), obs(-1), rules, T0).status is D

    def test_not_yet_valid(self, repo_rules):
        o = CertificateObservation(not_before=T0 + timedelta(days=1), not_after=T0 + timedelta(days=400),
                                   dns_names=("lb.example.test",), trusted=True)
        assert evaluate_certificate(target(), o, repo_rules, T0).status is D

    def test_wrong_host_name(self, repo_rules):
        ev = evaluate_certificate(target(), obs(200, host="other.example.test"), repo_rules, T0)
        assert ev.status is D and "host name" in ev.detail

    def test_untrusted(self, repo_rules):
        ev = evaluate_certificate(target(), obs(200, trusted=False, trust_error="self-signed"), repo_rules, T0)
        assert ev.status is D and "self-signed" in ev.detail

    def test_accepted_certificate_judged_on_dates_only(self, repo_rules):
        o = obs(200, host="other.example.test", trusted=False)
        ev = evaluate_certificate(target(verify=False), o, repo_rules, T0)
        assert ev.status is U and "trust not checked" in ev.detail
        assert evaluate_certificate(target(verify=False), obs(10, trusted=False), repo_rules, T0).status is G
        assert evaluate_certificate(target(verify=False), obs(-1, trusted=False), repo_rules, T0).status is D

    def test_trust_not_checked_is_not_a_failure(self, repo_rules):
        assert evaluate_certificate(target(), obs(200, trusted=None), repo_rules, T0).status is U

    def test_self_generated_sql_certificate(self, repo_rules):
        ev = evaluate_certificate(target("sql_server"), CertificateObservation(self_generated=True), repo_rules, T0)
        assert ev.status is U and "self-generated" in ev.detail

    def test_missing_dates_unknown(self, repo_rules):
        assert evaluate_certificate(target(), CertificateObservation(), repo_rules, T0).status is X


def test_days_left():
    assert days_left(T0 + timedelta(days=3, hours=1), T0) == 3
    assert days_left(T0 + timedelta(hours=5), T0) == 0
    assert days_left(T0 - timedelta(hours=1), T0) == -1


def test_report_marks_relay_not_scored(repo_rules):
    t = CertificateTarget("smtp_relay", "starttls", "smtp-relay.example.test", 8443, True)
    o = obs(20, host="smtp-relay.example.test")
    r = report(t, o, evaluate_certificate(t, o, repo_rules, T0), T0, T0)
    assert not r.scored and r.days_left == 20 and r.status is G and r.label == "SMTP relay"
