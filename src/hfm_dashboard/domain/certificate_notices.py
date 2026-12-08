"""Certificate notices (Q66, decision D37): a pure state machine per certificate (no I/O, no clock).

    enters the warning window (Degraded) -----------------------> CERT_EXPIRING (owners)
    still within it   --every certificate_reminder_every_days---> CERT_EXPIRING
    last certificate_near_expiry_days --every ..._near_expiry---> CERT_EXPIRING
    expired / not yet valid / untrusted / wrong host name (Down) -> CERT_INVALID (managers copied)
    still invalid     --every ..._near_expiry------------------->  CERT_INVALID
    valid again (Up) after a notice (send_recovery_notice) ------>  CERT_RENEWED

Sent although ``notify_on_degraded`` may be false, and not muted by maintenance windows: an expiry
date does not move for planned work. A certificate that cannot be read (Unknown) keeps its state;
the node's 'cannot monitor' warning covers it. States use the component notice state type under the
key ``certificate:<name>`` so they are saved and restored with the other notice states.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta

from hfm_dashboard.domain.certificates import LABEL, CertificateReport
from hfm_dashboard.domain.notices import CERTIFICATE_PREFIX, ComponentNoticeState, Notice, NoticeKind
from hfm_dashboard.domain.rules import Rules
from hfm_dashboard.domain.status import Status, worst


def certificate_key(certificate: str) -> str:
    return f"{CERTIFICATE_PREFIX}{certificate}"


def evaluate_certificate_notices(
    environment: str,
    previous: Mapping[str, ComponentNoticeState],
    reports: Sequence[CertificateReport],
    rules: Rules,
    now: datetime,
) -> tuple[dict[str, ComponentNoticeState], list[Notice]]:
    """``previous`` / the returned states hold only ``certificate:<name>`` keys."""
    n = rules.notices
    every = timedelta(days=n.certificate_reminder_every_days)
    near_every = timedelta(days=n.certificate_reminder_every_days_near_expiry)

    by_cert: dict[str, list[CertificateReport]] = {}
    for r in reports:
        by_cert.setdefault(r.certificate, []).append(r)

    states: dict[str, ComponentNoticeState] = {}
    notices: list[Notice] = []
    for cert, group in sorted(by_cert.items()):
        key = certificate_key(cert)
        prev = previous.get(key, ComponentNoticeState())
        known = [r for r in group if r.status is not Status.UNKNOWN]
        if not known:
            states[key] = prev
            continue
        status = worst([r.status for r in known])
        bad = [r for r in known if r.status is not Status.UP]
        lefts = [r.days_left for r in bad if r.days_left is not None]
        left = min(lefts) if lefts else None

        def notice(kind: NoticeKind, since: datetime | None, escalate: bool) -> Notice:
            return Notice(kind, environment, key, f"Certificate - {LABEL[cert]}", now, since,
                          tuple(r.node for r in bad if r.node), len(group), status is Status.DOWN, escalate,
                          False, (), tuple(f"{r.node or cert}: {r.detail}" for r in (bad or known)), left)

        st = prev
        if status is Status.DOWN:
            st = replace(prev, failing_since=prev.failing_since or now, clock_start=prev.clock_start or now)
            if not prev.escalated:
                notices.append(notice(NoticeKind.CERT_INVALID, st.failing_since, True))
                st = replace(st, first_sent_at=st.first_sent_at or now, last_sent_at=now, escalated=True)
            elif prev.last_sent_at is None or now - prev.last_sent_at >= near_every:
                notices.append(notice(NoticeKind.CERT_INVALID, st.failing_since, True))
                st = replace(st, last_sent_at=now, reminders_sent=st.reminders_sent + 1)
        elif status is Status.DEGRADED:
            st = replace(prev, failing_since=prev.failing_since or now, clock_start=prev.clock_start or now)
            near = left is not None and left <= n.certificate_near_expiry_days
            if prev.first_sent_at is None or prev.escalated:      # new, or no longer invalid
                notices.append(notice(NoticeKind.CERT_EXPIRING, st.failing_since, False))
                st = replace(st, first_sent_at=st.first_sent_at or now, last_sent_at=now, escalated=False)
            elif prev.last_sent_at is None or now - prev.last_sent_at >= (near_every if near else every):
                notices.append(notice(NoticeKind.CERT_EXPIRING, st.failing_since, False))
                st = replace(st, last_sent_at=now, reminders_sent=st.reminders_sent + 1)
        else:                                                     # Up
            if prev.first_sent_at is not None and n.send_recovery_notice:
                notices.append(notice(NoticeKind.CERT_RENEWED, prev.failing_since, False))
            st = ComponentNoticeState()
        states[key] = st
    return states, notices
