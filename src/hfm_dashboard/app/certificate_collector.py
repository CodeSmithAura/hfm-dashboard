"""Certificate collector: reads each certificate once per ``check_interval_hours`` and re-evaluates it at
every poll (days left change; the score must not wait for the next read).

A certificate that could not be read is tried again after ``retry_failed_after_minutes``. Reads run in
parallel. One result per (component, node) the certificate counts for feeds scoring; every certificate
(including the report-only SMTP relay) is also reported for the dashboard and certificate notices.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from hfm_dashboard.domain.certificates import (
    CertificateObservation,
    CertificateReport,
    CertificateTarget,
    evaluate_certificate,
    plan,
    report,
)
from hfm_dashboard.domain.environment import Environment
from hfm_dashboard.domain.evaluation import Evaluation
from hfm_dashboard.domain.rules import Rules
from hfm_dashboard.domain.status import CheckResult, Status
from hfm_dashboard.ports.certificates import CertificateQueryError, CertificateSource


@dataclass(frozen=True, slots=True)
class CertificateResults:
    nodes: list[CheckResult] = field(default_factory=list)            # feed scoring
    reports: list[CertificateReport] = field(default_factory=list)    # dashboard and notices


@dataclass(frozen=True, slots=True)
class _Read:
    at: datetime
    observation: CertificateObservation | None
    error: str = ""


def _key(t: CertificateTarget) -> tuple[str, str, int]:
    return t.certificate, t.host, t.port


class CertificateCollector:
    def __init__(self, env: Environment, rules: Rules, source: CertificateSource, max_workers: int = 8) -> None:
        self._rules = rules
        self._source = source
        self._targets = plan(env, rules)
        self._reads: dict[tuple[str, str, int], _Read] = {}
        self._max_workers = max_workers

    @property
    def targets(self) -> list[CertificateTarget]:
        return list(self._targets)

    def _due(self, t: CertificateTarget, now: datetime) -> bool:
        last = self._reads.get(_key(t))
        if last is None:
            return True
        rule = self._rules.checks.certificate
        wait = (timedelta(hours=rule.check_interval_hours) if last.observation is not None
                else timedelta(minutes=rule.retry_failed_after_minutes))
        return now - last.at >= wait

    def collect(self, observed_at: datetime) -> CertificateResults:
        due = [t for t in self._targets if self._due(t, observed_at)]
        if due:
            def read(t: CertificateTarget) -> _Read:
                try:
                    return _Read(observed_at, self._source.fetch(t))
                except CertificateQueryError as exc:
                    return _Read(observed_at, None, str(exc))

            with ThreadPoolExecutor(max_workers=min(self._max_workers, len(due))) as pool:
                for t, r in zip(due, pool.map(read, due)):
                    self._reads[_key(t)] = r

        out = CertificateResults()
        for t in self._targets:
            r = self._reads[_key(t)]
            if r.observation is None:
                ev = Evaluation(Status.UNKNOWN, f"certificate could not be read: {r.error}")
            else:
                ev = evaluate_certificate(t, r.observation, self._rules, observed_at)
            for cid, node in t.scored_on:
                out.nodes.append(CheckResult(component=cid, node=node, check=t.check, status=ev.status,
                                             observed_at=observed_at, detail=f"certificate: {ev.detail}"))
            out.reports.append(report(t, r.observation, ev, r.at, observed_at))
        return out

