"""Certificate notices: first warning, reminders, invalid (escalated), renewed (Q66, D37)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hfm_dashboard.domain.certificate_notices import certificate_key, evaluate_certificate_notices
from hfm_dashboard.domain.certificates import CertificateReport
from hfm_dashboard.domain.notices import ComponentNoticeState, NoticeKind
from hfm_dashboard.domain.rules import Rules
from hfm_dashboard.domain.status import Status

U, G, D, X = Status.UP, Status.DEGRADED, Status.DOWN, Status.UNKNOWN
NOW = datetime(2026, 12, 8, 6, 0, tzinfo=UTC)
DAY = timedelta(days=1)
KEY = certificate_key("sql_server")


def rep(status=G, days=20, node="db_node_01", certificate="sql_server", detail=None):
    return CertificateReport(certificate, "SQL Server", status, detail or f"expires ({days} day(s) left)", node=node,
                             days_left=days, scored_on=(("sql_server", node),) if node else ())


def run(rules, reports, previous=None, now=NOW):
    return evaluate_certificate_notices("PROD", previous or {}, reports, rules, now)


def drive(rules, days_by_day, status_by_day=None, start=NOW):
    """One evaluation per day; returns [(day, kind)] of notices sent."""
    states, sent = {}, []
    for i, days in enumerate(days_by_day):
        status = (status_by_day or {}).get(i, G if days is not None and days <= 30 else U)
        states, notices = run(rules, [rep(status, days)], states, start + i * DAY)
        sent += [(i, n.kind) for n in notices]
    return sent


class TestExpiring:
    def test_first_notice_when_entering_window(self, repo_rules):
        states, (n,) = run(repo_rules, [rep(G, 30)])
        assert n.kind is NoticeKind.CERT_EXPIRING and n.component == KEY and n.days_left == 30
        assert n.display_name == "Certificate - SQL Server" and not n.escalate and n.affected_nodes == ("db_node_01",)
        assert states[KEY].first_sent_at == NOW

    def test_weekly_then_daily_reminders(self, repo_rules):
        sent = drive(repo_rules, list(range(30, 0, -1)))       # 30 days left down to 1
        days = [i for i, _ in sent]
        # first at 30 days left, weekly at 23, 16, 9; daily from 7 days left (near expiry)
        assert days[:4] == [0, 7, 14, 21]
        assert days[4:] == list(range(23, 30))
        assert all(k is NoticeKind.CERT_EXPIRING for _, k in sent)

    def test_timings_from_rules(self, rules_dict):
        rules_dict["notices"]["certificate_reminder_every_days"] = 3
        rules_dict["notices"]["certificate_near_expiry_days"] = 0
        sent = drive(Rules.model_validate(rules_dict), [20, 19, 18, 17, 16, 15, 14])
        assert [i for i, _ in sent] == [0, 3, 6]

    def test_no_notice_while_valid(self, repo_rules):
        states, notices = run(repo_rules, [rep(U, 200)])
        assert notices == [] and states[KEY] == ComponentNoticeState()


class TestInvalid:
    def test_invalid_escalates_immediately_and_repeats_daily(self, repo_rules):
        sent = drive(repo_rules, [-1, -2, -3], {0: D, 1: D, 2: D})
        assert sent == [(0, NoticeKind.CERT_INVALID), (1, NoticeKind.CERT_INVALID), (2, NoticeKind.CERT_INVALID)]
        _, (n,) = run(repo_rules, [rep(D, -1)])
        assert n.escalate and n.full_outage

    def test_expiring_then_expired(self, repo_rules):
        sent = drive(repo_rules, [2, 1, -1], {2: D})
        assert [k for _, k in sent] == [NoticeKind.CERT_EXPIRING, NoticeKind.CERT_EXPIRING, NoticeKind.CERT_INVALID]

    def test_back_to_expiring_sends_new_warning(self, repo_rules):
        states, _ = run(repo_rules, [rep(D, 10, detail="not trusted")])
        states, (n,) = run(repo_rules, [rep(G, 10)], states, NOW + timedelta(hours=1))
        assert n.kind is NoticeKind.CERT_EXPIRING and not states[KEY].escalated


class TestRenewed:
    def test_renewed_after_notice(self, repo_rules):
        states, _ = run(repo_rules, [rep(G, 5)])
        states, (n,) = run(repo_rules, [rep(U, 395)], states, NOW + DAY)
        assert n.kind is NoticeKind.CERT_RENEWED and n.since == NOW and states[KEY] == ComponentNoticeState()

    def test_no_renewed_without_earlier_notice(self, repo_rules):
        assert run(repo_rules, [rep(U, 300)])[1] == []

    def test_renewed_follows_send_recovery_notice(self, rules_dict):
        rules_dict["notices"]["send_recovery_notice"] = False
        rules = Rules.model_validate(rules_dict)
        states, _ = run(rules, [rep(G, 5)])
        assert run(rules, [rep(U, 395)], states, NOW + DAY)[1] == []


class TestUnknownAndGrouping:
    def test_unreadable_keeps_state(self, repo_rules):
        states, _ = run(repo_rules, [rep(G, 5)])
        again, notices = run(repo_rules, [rep(X, None)], states, NOW + 3 * DAY)
        assert notices == [] and again[KEY] == states[KEY]

    def test_per_node_certificates_grouped(self, repo_rules):
        reports = [rep(G, 12, node="web_node_01", certificate="winrm"),
                   rep(U, 200, node="web_node_02", certificate="winrm"),
                   rep(G, 25, node="hfm_node_01", certificate="winrm")]
        _, (n,) = run(repo_rules, reports)
        assert n.component == "certificate:winrm" and n.affected_nodes == ("web_node_01", "hfm_node_01")
        assert n.days_left == 12 and n.total_nodes == 3 and len(n.details) == 2

    def test_shared_endpoint_detail_named_after_certificate(self, repo_rules):
        _, (n,) = run(repo_rules, [rep(G, 9, node="", certificate="smtp_relay")])
        assert n.affected_nodes == () and n.details[0].startswith("smtp_relay: ")

    def test_not_muted_by_maintenance_or_notify_on_degraded(self, repo_rules):
        assert repo_rules.notices.notify_on_degraded is False
        assert run(repo_rules, [rep(G, 29)])[1]     # sent anyway: maintenance is not even an input
