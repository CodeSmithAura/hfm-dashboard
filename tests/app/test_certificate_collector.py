"""Certificate collector (read once a day, re-evaluated every poll) and its effect on the score (D37)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from hfm_dashboard.adapters.fake_certificates import FakeCertificateSource
from hfm_dashboard.app.certificate_collector import CertificateCollector
from hfm_dashboard.app.poller import Poller
from hfm_dashboard.config.environment_loader import parse_environments
from hfm_dashboard.domain.certificates import CertificateObservation
from hfm_dashboard.domain.scoring import Band
from hfm_dashboard.domain.status import Status
from tests.app.test_poller import Clock, healthy_collectors
from tests.conftest import FILLED, T0

U, G, D, X = Status.UP, Status.DEGRADED, Status.DOWN, Status.UNKNOWN
LB, DB, RELAY = "lb.example.test", "db-node-01.example.test", "smtp-relay.example.test"


@pytest.fixture(scope="module")
def envs(repo_rules):
    return parse_environments(FILLED, repo_rules).environments


def cert(days: float, host: str, trusted: bool | None = True) -> CertificateObservation:
    return CertificateObservation(not_before=T0 - timedelta(days=300), not_after=T0 + timedelta(days=days),
                                  subject=f"CN={host}", issuer="CN=Example Test Root CA", dns_names=(host,),
                                  trusted=trusted)


def source(**days_by_host) -> FakeCertificateSource:
    hosts = {"lb": LB, "db": DB, "relay": RELAY}
    certs = {}
    for name, host in hosts.items():
        days = days_by_host.get(name, 200)
        for certificate in ("load_balancer", "weblogic_admin", "sql_server", "smtp_relay"):
            certs[(certificate, host)] = cert(days, host)
    return FakeCertificateSource(certs)


class TestCollector:
    def test_results_per_scored_cell_and_reports(self, envs, repo_rules):
        out = CertificateCollector(envs["PROD"], repo_rules, source()).collect(T0)
        cells = sorted((r.component, r.node, r.check) for r in out.nodes)
        assert cells == [("admin_server", "web_node_01", "certificate:weblogic_admin"),
                         ("ohs_load_balancer", "web_node_01", "certificate:load_balancer"),
                         ("ohs_load_balancer", "web_node_02", "certificate:load_balancer"),
                         ("sql_server", "db_node_01", "certificate:sql_server")]
        assert all(r.status is U and r.detail.startswith("certificate: valid until") for r in out.nodes)
        assert [r.certificate for r in out.reports] == ["load_balancer", "weblogic_admin", "sql_server", "smtp_relay"]
        assert [r.scored for r in out.reports] == [True, True, True, False]

    def test_read_once_per_interval_but_evaluated_every_poll(self, envs, repo_rules):
        src = source(lb=30.5)
        c = CertificateCollector(envs["PROD"], repo_rules, src)
        first = c.collect(T0)
        assert len(src.calls) == 4
        lb = next(r for r in first.reports if r.certificate == "load_balancer")
        assert lb.status is U and lb.days_left == 30

        later = c.collect(T0 + timedelta(hours=23))       # not read again, but a day closer
        assert len(src.calls) == 4
        lb = next(r for r in later.reports if r.certificate == "load_balancer")
        assert lb.status is G and lb.days_left == 29 and lb.checked_at == T0

        c.collect(T0 + timedelta(hours=24))                # check_interval_hours: 24
        assert len(src.calls) == 8

    def test_interval_from_rules(self, envs, rules_dict, repo_rules):
        data = repo_rules.model_dump()
        data["checks"]["certificate"]["check_interval_hours"] = 1
        from hfm_dashboard.domain.rules import Rules
        rules = Rules.model_validate(data)
        src = source()
        c = CertificateCollector(envs["PROD"], rules, src)
        c.collect(T0)
        c.collect(T0 + timedelta(hours=1))
        assert len(src.calls) == 8

    def test_failed_read_unknown_and_retried_sooner(self, envs, repo_rules):
        src = source()
        src.failures[("sql_server", DB)] = "WinRM timed out"
        c = CertificateCollector(envs["PROD"], repo_rules, src)
        out = c.collect(T0)
        sql = next(r for r in out.nodes if r.check == "certificate:sql_server")
        assert sql.status is X and "could not be read: WinRM timed out" in sql.detail

        c.collect(T0 + timedelta(minutes=14))
        assert len(src.calls) == 4
        del src.failures[("sql_server", DB)]
        out = c.collect(T0 + timedelta(minutes=15))          # retry_failed_after_minutes: 15
        assert len(src.calls) == 5
        assert next(r for r in out.nodes if r.check == "certificate:sql_server").status is U

    def test_no_targets(self, envs, repo_rules):
        env = envs["NONPROD"]
        env = env.model_copy(update={
            "weblogic": env.weblogic.model_copy(update={"admin_url": "http://wls.example.test:8443"}),
            "notices": env.notices.model_copy(update={"starttls": False})})
        src = source()
        out = CertificateCollector(env, repo_rules, src).collect(T0)
        assert [r.certificate for r in out.reports] == ["sql_server"]


def poll(envs, rules, certificates, polls=1, env="PROD"):
    collectors = healthy_collectors(envs[env], rules)
    collectors = type(collectors)(collectors.services, collectors.weblogic, collectors.prober, collectors.sql,
                                  collectors.host, certificates)
    p = Poller(env, envs[env], rules, collectors, clock=Clock())
    snap = None
    for _ in range(polls):
        snap = p.poll_once()
    return snap


class TestScoring:
    """Pins the consequences told to the application team (Q66)."""

    def test_all_valid_is_100(self, envs, repo_rules):
        s = poll(envs, repo_rules, source())
        assert s.score.overall_pct == 100.0 and len(s.certificates) == 4
        assert sum(r.check.startswith("certificate:") for r in s.results) == 4

    def test_user_url_expiring_degrades_ohs(self, envs, repo_rules):
        s = poll(envs, repo_rules, source(lb=20))
        assert s.node_states[("ohs_load_balancer", "web_node_01")].status is G
        assert s.score.components["ohs_load_balancer"].score_pct == 50.0
        assert s.score.band is Band.AMBER

    def test_user_url_expired_caps_score(self, envs, repo_rules):
        s = poll(envs, repo_rules, source(lb=-1), polls=2)       # Down confirmed after two polls
        assert s.score.capped_by == ("ohs_load_balancer",) and s.score.overall_pct == 0.0

    def test_sql_expired_caps_score_unless_overridden(self, envs, repo_rules):
        s = poll(envs, repo_rules, source(db=-1), polls=2)
        assert s.score.capped_by == ("sql_server",)
        data = repo_rules.model_dump()
        data["checks"]["certificate"]["expired_status_overrides"] = {"sql_server": "degraded"}
        from hfm_dashboard.domain.rules import Rules
        s = poll(envs, Rules.model_validate(data), source(db=-1), polls=2)
        assert not s.score.capped_by and s.node_states[("sql_server", "db_node_01")].status is G

    def test_relay_never_scored(self, envs, repo_rules):
        s = poll(envs, repo_rules, source(relay=-5), polls=2)
        assert s.score.overall_pct == 100.0
        relay = next(r for r in s.certificates if r.certificate == "smtp_relay")
        assert relay.status is D and not relay.scored

    def test_unreadable_certificate_leaves_node_unknown(self, envs, repo_rules):
        src = source()
        src.failures[("sql_server", DB)] = "WinRM timed out"
        s = poll(envs, repo_rules, src)
        assert s.node_states[("sql_server", "db_node_01")].status is X

    def test_failing_collector_is_contained(self, envs, repo_rules):
        class Boom:
            def fetch(self, target):
                raise RuntimeError("bug")
        s = poll(envs, repo_rules, Boom())
        assert "certificates" in s.collector_errors
        assert s.node_states[("sql_server", "db_node_01")].status is X


def test_summary_lists_certificates_not_up(envs, repo_rules):
    from hfm_dashboard.app.main import summarise
    lines = summarise(poll(envs, repo_rules, source(lb=20, relay=-3), polls=2))
    assert any(x.startswith("  certificate load_balancer: DEGRADED - expires on") for x in lines)
    assert any(x.startswith("  certificate smtp_relay: DOWN - expired on") and x.endswith("(not scored)")
               for x in lines)
