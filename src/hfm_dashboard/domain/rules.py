"""Typed, validated model of config/rules.yaml.

Every section rejects unknown keys, so a typo in rules.yaml stops the program at start-up
instead of silently falling back to a default. Defaults below exist only for optional flags;
every threshold, weight and timing must be present in the file.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Pct = Annotated[float, Field(ge=0, le=100)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --------------------------------------------------------------------------- 1. checks

class StateMapCheck(_Strict):
    """Maps a state string reported by the target to Up / Degraded / Down."""

    up: list[str]
    degraded: list[str]
    down: list[str]

    @model_validator(mode="after")
    def _disjoint(self) -> StateMapCheck:
        seen: dict[str, str] = {}
        for bucket in ("up", "degraded", "down"):
            for state in getattr(self, bucket):
                if state in seen:
                    raise ValueError(f"state {state!r} listed under both {seen[state]} and {bucket}")
                seen[state] = bucket
        return self


class WindowsServiceCheck(StateMapCheck):
    timeout_seconds: int = Field(gt=0)   # per-host WinRM connection / operation timeout


class UrlProbeCheck(_Strict):
    timeout_seconds: float = Field(gt=0)
    up_on_http_status: list[int] = Field(min_length=1)   # any code in neither list = Degraded
    down_on_http_status: list[int]
    degraded_after_seconds: dict[str, float]

    @model_validator(mode="after")
    def _thresholds_below_timeout(self) -> UrlProbeCheck:
        both = set(self.up_on_http_status) & set(self.down_on_http_status)
        if both:
            raise ValueError(f"HTTP status {sorted(both)} listed in both up_on_ and down_on_http_status")
        for probe, secs in self.degraded_after_seconds.items():
            if not 0 < secs < self.timeout_seconds:
                raise ValueError(
                    f"degraded_after_seconds.{probe}={secs} must be > 0 and below timeout_seconds"
                )
        return self


class WeblogicServerCheck(StateMapCheck):
    """Lifecycle state map (up/degraded/down) plus a separate health-state map."""

    health_up: list[str]
    health_degraded: list[str]
    health_down: list[str]
    timeout_seconds: int = Field(gt=0)   # WebLogic REST request timeout
    # Informational: WebLogic itself decides when a thread is stuck (server setting, checked by
    # discovery); the collector reads WebLogic's stuck-thread count.
    stuck_thread_max_time_seconds: int = Field(gt=0)
    degraded_if_stuck_threads_above: int = Field(ge=0)
    degraded_if_heap_used_pct_above: Pct

    @model_validator(mode="after")
    def _health_disjoint(self) -> WeblogicServerCheck:
        seen: dict[str, str] = {}
        for bucket in ("health_up", "health_degraded", "health_down"):
            for state in getattr(self, bucket):
                if state in seen:
                    raise ValueError(f"health state {state!r} listed under both {seen[state]} and {bucket}")
                seen[state] = bucket
        return self

    def health_map(self) -> StateMapCheck:
        return StateMapCheck(up=self.health_up, degraded=self.health_degraded, down=self.health_down)


class SqlServerCheck(_Strict):
    down_if_service_not_running: bool
    timeout_seconds: int = Field(gt=0)   # connection and per-query timeout
    degraded_if_blocking_longer_than_minutes: float = Field(gt=0)
    degraded_if_deadlocks_in_15_min_above: int = Field(ge=0)
    degraded_if_log_used_pct_above: Pct
    degraded_if_tempdb_used_pct_above: Pct
    degraded_if_disk_free_pct_below: Pct
    down_if_disk_free_pct_below: Pct
    degraded_if_no_backup_in_last_hours: float = Field(gt=0)   # full or differential, per EPM database
    degraded_if_agent_job_failed_in_last_hours: float = Field(gt=0)
    degraded_if_query_running_longer_than_minutes: float = Field(gt=0)

    @model_validator(mode="after")
    def _disk_order(self) -> SqlServerCheck:
        if self.down_if_disk_free_pct_below > self.degraded_if_disk_free_pct_below:
            raise ValueError("down_if_disk_free_pct_below must not exceed degraded_if_disk_free_pct_below")
        return self


class DiskCheck(_Strict):
    degraded_if_free_pct_below: Pct
    down_if_free_pct_below: Pct

    @model_validator(mode="after")
    def _order(self) -> DiskCheck:
        if self.down_if_free_pct_below > self.degraded_if_free_pct_below:
            raise ValueError("down_if_free_pct_below must not exceed degraded_if_free_pct_below")
        return self


class EventLogCheck(_Strict):
    lookback_minutes: int = Field(gt=0)
    service_crash_event_ids: list[int] = Field(min_length=1)
    unexpected_shutdown_event_ids: list[int]


CertStatus = Literal["down", "degraded"]

# Certificates that can be checked (decision D37). Scored ones are named in components' checks as
# ``certificate:<name>``; ``smtp_relay`` belongs to no HFM component and is reported only.
SCORED_CERTIFICATES = ("load_balancer", "weblogic_admin", "managed_server", "winrm", "sql_server")
REPORT_ONLY_CERTIFICATES = ("smtp_relay",)
CERTIFICATES = SCORED_CERTIFICATES + REPORT_ONLY_CERTIFICATES


class CertificateCheck(_Strict):
    """TLS certificate validity (Q66): expiry warning, expired / not yet valid / untrusted / wrong name."""

    degraded_if_expires_within_days: int = Field(ge=1)
    expired_status: CertStatus                                  # what an expired certificate counts as
    expired_status_overrides: dict[str, CertStatus] = Field(default_factory=dict)   # certificate -> status
    check_interval_hours: float = Field(gt=0)                   # certificates are read this often
    retry_failed_after_minutes: float = Field(gt=0)             # a certificate that could not be read
    timeout_seconds: int = Field(gt=0)                          # per TLS handshake

    @field_validator("expired_status_overrides")
    @classmethod
    def _known(cls, overrides: dict[str, str]) -> dict[str, str]:
        unknown = sorted(set(overrides) - set(CERTIFICATES))
        if unknown:
            raise ValueError(f"unknown certificate(s) {unknown}; known: {list(CERTIFICATES)}")
        return overrides

    def expired_status_of(self, certificate: str) -> CertStatus:
        return self.expired_status_overrides.get(certificate, self.expired_status)


class Checks(_Strict):
    windows_service: WindowsServiceCheck
    url_probe: UrlProbeCheck
    weblogic_server: WeblogicServerCheck
    sql_server: SqlServerCheck
    disk: DiskCheck
    event_log: EventLogCheck
    certificate: CertificateCheck
    confirm_down_after_consecutive_failures: int = Field(ge=1)


CHECK_TYPES = ("windows_service", "url_probe", "weblogic_server", "sql_server", "disk", "event_log",
               "certificate")

# --------------------------------------------------------------------------- 2. components

class Component(_Strict):
    display_name: str = Field(min_length=1)
    nodes: list[str] = Field(min_length=1)
    checks: list[str] = Field(min_length=1)
    criticality: str
    enabled: bool = True
    hard_dependency: bool = False
    single_point_of_failure: bool = False
    lb_probe: bool = False

    @field_validator("nodes")
    @classmethod
    def _unique_nodes(cls, nodes: list[str]) -> list[str]:
        if len(set(nodes)) != len(nodes):
            raise ValueError("nodes must be unique")
        return nodes


# --------------------------------------------------------------------------- 3. scoring

class NodePoints(_Strict):
    up: Pct
    degraded: Pct
    down: Pct

    @model_validator(mode="after")
    def _ordered(self) -> NodePoints:
        if not self.up >= self.degraded >= self.down:
            raise ValueError("node_points must satisfy up >= degraded >= down")
        return self


class Bands(_Strict):
    green_min_pct: Pct
    amber_min_pct: Pct

    @model_validator(mode="after")
    def _ordered(self) -> Bands:
        if self.amber_min_pct > self.green_min_pct:
            raise ValueError("amber_min_pct must not exceed green_min_pct")
        return self


class Scoring(_Strict):
    node_points: NodePoints
    multi_node_mode: Literal["node_share"]
    overall: Literal["weighted_average"]
    # exclude:       an Unknown node is left out of its component's node share; a component with
    #                no known node is left out of the overall score.
    # count_as_down: an Unknown node scores and counts as Down.
    unknown_nodes: Literal["exclude", "count_as_down"]
    hard_dependency_cap_pct: Pct
    bands: Bands


# --------------------------------------------------------------------------- 4. notices etc.

class Notices(_Strict):
    channel: Literal["email"]
    first_notice_after_minutes: float = Field(gt=0)
    first_notice_after_minutes_close: float = Field(gt=0)
    repeat_every_minutes: float = Field(gt=0)
    escalate_to_manager_after_minutes: float = Field(gt=0)
    notify_on_degraded: bool
    notify_on_partial_outage: bool       # a Down node notifies although the component is only Degraded
    warn_when_unknown_after_minutes: float = Field(gt=0)
    send_recovery_notice: bool
    require_acknowledgement: Literal[False]   # acknowledgement needs the dashboard (not built yet)
    group_downstream_under_root_cause: bool
    include_restart_guidance: bool
    restart_order: list[str]             # component ids in start order (restart guidance)
    auto_restart: Literal[False]  # hard rule 3: read-only against HFM
    owners_file: str
    smtp_timeout_seconds: float = Field(gt=0)
    # Certificate notices (Q66): sent although notify_on_degraded may be false; not muted by maintenance.
    certificate_reminder_every_days: float = Field(gt=0)
    certificate_reminder_every_days_near_expiry: float = Field(gt=0)   # also while expired / invalid
    certificate_near_expiry_days: int = Field(ge=0)

    @model_validator(mode="after")
    def _certificate_reminders(self) -> Notices:
        if self.certificate_reminder_every_days_near_expiry > self.certificate_reminder_every_days:
            raise ValueError("certificate_reminder_every_days_near_expiry must not exceed "
                             "certificate_reminder_every_days")
        return self


class CloseCalendar(_Strict):
    business_days_before_month_end: int = Field(ge=0)
    business_days_after_month_start: int = Field(ge=0)
    quarter_end_months: list[int]
    extra_dates: list[date]

    @field_validator("quarter_end_months")
    @classmethod
    def _months(cls, months: list[int]) -> list[int]:
        if any(not 1 <= m <= 12 for m in months):
            raise ValueError("quarter_end_months must be between 1 and 12")
        return months


class Maintenance(_Strict):
    suppress_notices_in_window: bool
    show_on_dashboard_as: str
    windows_file: str
    max_window_hours: int = Field(gt=0)


class Collection(_Strict):
    poll_interval_seconds: int = Field(gt=0)
    store_times_in: Literal["UTC"]  # hard rule 5
    history_retention_days: int = Field(gt=0)
    history_views_enabled: bool


class MonitorService(_Strict):
    """The monitor's own Windows service (recovery, stop and log retention) - never an HFM service."""

    restart_after_failure_seconds: list[int] = Field(min_length=1, max_length=3)
    reset_failure_count_after_hours: int = Field(gt=0)
    stop_timeout_seconds: int = Field(gt=0)
    log_keep_days: int = Field(gt=0)

    @field_validator("restart_after_failure_seconds")
    @classmethod
    def _delays(cls, delays: list[int]) -> list[int]:
        if any(not 1 <= d <= 86400 for d in delays):
            raise ValueError("restart_after_failure_seconds must be between 1 and 86400")
        return delays


class EnvironmentRules(_Strict):
    notices_enabled: bool


# --------------------------------------------------------------------------- root

class Rules(_Strict):
    version: Literal[1]
    checks: Checks
    criticality_weights: dict[str, int]
    components: dict[str, Component] = Field(min_length=1)
    scoring: Scoring
    notices: Notices
    close_calendar: CloseCalendar
    maintenance: Maintenance
    collection: Collection
    monitor_service: MonitorService
    environments: dict[str, EnvironmentRules] = Field(min_length=1)

    @field_validator("criticality_weights")
    @classmethod
    def _weights_in_range(cls, weights: dict[str, int]) -> dict[str, int]:
        if not weights:
            raise ValueError("criticality_weights must not be empty")
        for name, w in weights.items():
            if not 1 <= w <= 100:
                raise ValueError(f"criticality weight {name}={w} out of range 1..100")
        return weights

    @model_validator(mode="after")
    def _cross_references(self) -> Rules:
        if not any(c.enabled for c in self.components.values()):
            raise ValueError("no enabled components")
        for kind in ("windows_service", "weblogic_server", "sql_server"):
            if getattr(self.checks, kind).timeout_seconds >= self.collection.poll_interval_seconds:
                raise ValueError(f"checks.{kind}.timeout_seconds must be below "
                                 "collection.poll_interval_seconds")
        # A certificate is read with up to two handshakes (read, then trust check) in a poll.
        if 2 * self.checks.certificate.timeout_seconds >= self.collection.poll_interval_seconds:
            raise ValueError("2 x checks.certificate.timeout_seconds must be below collection.poll_interval_seconds")
        if self.notices.certificate_near_expiry_days > self.checks.certificate.degraded_if_expires_within_days:
            raise ValueError("notices.certificate_near_expiry_days must not exceed "
                             "checks.certificate.degraded_if_expires_within_days")
        longest = max([getattr(self.checks, k).timeout_seconds
                       for k in ("windows_service", "weblogic_server", "sql_server", "url_probe")]
                      + [2 * self.checks.certificate.timeout_seconds])
        if self.monitor_service.stop_timeout_seconds <= longest:
            raise ValueError("monitor_service.stop_timeout_seconds must be above every check timeout_seconds "
                             f"({longest}) so a stop lets the running poll finish")
        probes = self.checks.url_probe.degraded_after_seconds
        for cid, comp in self.components.items():
            if comp.criticality not in self.criticality_weights:
                raise ValueError(
                    f"component {cid}: criticality {comp.criticality!r} not in criticality_weights"
                )
            for ref in comp.checks:
                kind, _, arg = ref.partition(":")
                if kind not in CHECK_TYPES:
                    raise ValueError(f"component {cid}: unknown check {ref!r}")
                if kind == "url_probe":
                    if arg not in probes:
                        raise ValueError(
                            f"component {cid}: {ref!r} needs a probe name from "
                            f"checks.url_probe.degraded_after_seconds {sorted(probes)}"
                        )
                elif kind == "certificate":
                    if arg not in SCORED_CERTIFICATES:
                        raise ValueError(f"component {cid}: {ref!r} needs a certificate from "
                                         f"{list(SCORED_CERTIFICATES)}")
                    if arg == "managed_server" and sum(r.startswith("url_probe:") for r in comp.checks) != 1:
                        raise ValueError(f"component {cid}: certificate:managed_server needs exactly one "
                                         "url_probe check (its port is the managed server's)")
                    if arg == "sql_server" and "windows_service" not in comp.checks:
                        raise ValueError(f"component {cid}: certificate:sql_server needs a windows_service "
                                         "check (the instance is found from the service name)")
                elif arg:
                    raise ValueError(f"component {cid}: check {kind!r} takes no argument")
            if "event_log" in comp.checks and "windows_service" not in comp.checks:
                raise ValueError(f"component {cid}: event_log needs a windows_service check "
                                 "(crash events are matched by service name)")
        order = self.notices.restart_order
        for cid in order:
            if cid not in self.components:
                raise ValueError(f"notices.restart_order: unknown component {cid!r}")
        if len(set(order)) != len(order):
            raise ValueError("notices.restart_order: a component is listed twice")
        return self

    def enabled_components(self) -> dict[str, Component]:
        return {cid: c for cid, c in self.components.items() if c.enabled}

    def weight_of(self, component_id: str) -> int:
        return self.criticality_weights[self.components[component_id].criticality]
