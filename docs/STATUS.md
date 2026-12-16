# Status (update as things change)

Last updated: 16 Dec 2026 (NONPROD 100%: HFM Web probe path fixed, WebLogic login set; before that, 8 Dec: slice 21 certificate check merged, 0.2.0; Q66 confirmed; dashboard sharing advice)

## Plan
- Target go-live: 30 Nov 2026 (production), with shadow mode from 26 Nov.
- Live schedule with forecast dates: `docs/delivery_plan.xlsx` (dates recalculate from actuals).
- Build: slices 1-14 done and merged (collectors, poll loop, history, notices, email, dashboard);
  slices 17 (Windows service, smoke-tested) and 18 (maintenance file) merged 19 Nov (#9, #10).
  Slice 19 (NONPROD-only, domain user service account) 23 Nov; slice 20 (install hardening) 24 Nov;
  slice 21 (certificate validity check, Q66) 8 Dec. Remaining: 16 login probe, 15 HTTPS + login.
- Monitoring server (A06) provided 19 Nov. 23 Nov: production access delayed; the client gave access
  to NONPROD only, with an ordinary domain user account instead of the gMSA (interim, D33 / D34, Q64).
  Nothing has run against a real server yet; A09-A11 still open; design sign-off A12 open.

## Build progress

### Completed
- Slice 1 (4 Nov): status model, rules.yaml validation and scoring engine, 120 tests passing.
  - Status model: Up / Degraded / Down / Unknown. A node is Down only after
    `confirm_down_after_consecutive_failures` failed polls; recovery shows straight away; UTC enforced.
  - rules.yaml validation: unknown keys, duplicate keys, weights out of range, unordered points or bands
    and broken check references all stop the program. `auto_restart: false` and UTC storage enforced.
  - Scoring engine (pure function): node share, weighted average, hard-dependency cap, bands.
  - Project skeleton: `pyproject.toml`, `src/hfm_dashboard/{domain,config}`, `tests/`; a test keeps
    I/O libraries out of the domain. Setup steps in README.
  - New rules key `scoring.unknown_nodes` (ASSUMED Q53) and query Q53 added to the query log.
  - Design decisions D12-D16 recorded in `docs/decisions.md`.
  - Committed (`b5f03ae`).
- Slice 2 (10 Nov): check evaluation, 211 tests passing.
  - `domain/evaluation.py` (pure): typed observations per check type (service state, URL probe,
    WebLogic runtime, SQL Server metrics) -> Up / Degraded / Down / Unknown with a reason, all
    thresholds from rules.yaml `checks:`.
  - Missing metric or unlisted state -> Unknown; the current production disks (Q52) evaluate as Degraded.
  - New rules key `checks.url_probe.up_on_http_status` (ASSUMED Q54) and query Q54 added. Decision D17.
  - Committed (`f2cb744`).
- Slice 3 (10 Nov): environments.yaml loader and start-up gate, 248 tests passing.
  - `domain/environment.py`: strict model (nodes, roles, ports 1..65535, per-node service names,
    secret names) and cross-checks against rules.yaml; `nodes_of()` / `service_name()` for collectors.
  - `config/environment_loader.py`: refuses any `{{PLACEHOLDER}}` left in a value, lists each by
    path; clear error for an unquoted placeholder. `config/startup.py`: `load_configuration()` loads
    rules.yaml then environments.yaml and refuses to start on any problem (hard rule 6).
  - Tests fill the shipped template with invented values, proving template and rules.yaml agree.
  - Shared strict YAML reading moved to `config/yaml_loader.py`. Decision D18.
  - Committed (`b30e347`).
- Slice 4 (10 Nov): Windows services collector, 291 tests passing.
  - Port `ports/windows_services.py`; adapter `adapters/winrm_services.py` (pypsrp, read-only
    `Get-Service`, Name then DisplayName match, gMSA identity, no stored password); fake
    `adapters/fake_services.py`; collector `app/service_collector.py` (one query per host, in parallel,
    per-node service names, Unknown for an unreachable host).
  - New `winrm:` block (port placeholder, SSL, auth) in the environment template; new rules key
    `checks.windows_service.timeout_seconds` (ASSUMED Q40). Decision D19.
  - Sample responses in `tests/fixtures/winrm/` are synthetic (script output format); replace with
    masked recordings from the development servers when access allows.
  - Not run against a real server yet (needs A06-A08, or permitted development access).
  - Committed (`dec29de`).

- Slice 5 (17 Nov): operator command `hfm-check-services`, 322 tests passing.
  - `tools/check_services.py`: runs the services collector for one environment, prints component /
    node / status / reason (node keys, not hosts); exit 0 all Up, 1 not Up, 2 config problem.
  - `--record DIR`: masked raw responses per node plus a summary (`tools/masking.py`: hosts, short
    names, DNS suffixes, user name, IPv4); nothing written if anything real remains.
  - `--username` prompts for the password; refused for PROD (D11). Only the chosen environment's block
    of environments.yaml must be filled in (`only_environment` loader option). Decision D20.
  - Smoke-tested with the real pypsrp adapter against invented hosts: clean Unknown results, no crash.
  - Committed (`664d153`) on `feature/slice5-service-check`.
- Slice 6 (17 Nov): WebLogic collector, 380 tests passing.
  - Port `ports/weblogic.py`; adapter `adapters/weblogic_rest.py` (httpx; one read-only bulk search on
    the Admin Server: lifecycle state, health, stuck threads, heap); fake `adapters/fake_weblogic.py`;
    collector `app/weblogic_collector.py` (server name per node from environments.yaml).
  - rules.yaml: health map `health_up/degraded/down` (ASSUMED Q22), WARNING moved from lifecycle to
    health, STARTING / SHUTTING_DOWN Degraded, FAILED_NOT_RESTARTABLE Down, `timeout_seconds` (ASSUMED Q40).
  - environments template: `weblogic:` block (admin URL placeholder, server names per node); the
    cross-checks now cover WebLogic server names too.
  - Secret store port `ports/secrets.py`; interim adapter reads environment variables
    (`adapters/env_secrets.py`) until Q55 is decided. Queries Q55, Q56 added. Decision D21.
  - Synthetic REST samples in `tests/fixtures/weblogic/`; not run against a real Admin Server yet (A09).
  - Committed (`0573d48`) on `feature/slice6-weblogic`.
- Slice 7 (17 Nov): URL probe collector, 404 tests passing.
  - Port `ports/url_probe.py`; adapter `adapters/http_probe.py` (httpx GET, no credentials, redirects
    not followed, timed); fake `adapters/fake_probe.py`; collector `app/probe_collector.py`.
  - Per-node probes straight to each web node's managed-server port (`url_probes` block in the
    environment template; scheme ASSUMED Q58). Load-balancer probes reported separately under node
    `load_balancer`, kept out of scoring until Q57 is answered. Decision D22.
  - TLS verified against the Windows certificate store (`adapters/tls.py`, truststore), now also used
    by the WebLogic adapter.
  - Open point for the poll loop: `checks.url_probe.timeout_seconds` (60) equals
    `collection.poll_interval_seconds` (60), so a hanging probe can last a whole poll; the loop must
    not start overlapping polls, or the timeout should be lowered.
  - Committed (`a5f5fef`) on `feature/slice7-url-probes`.

- Slice 8 (17 Nov): SQL Server collector, 438 tests passing.
  - Port `ports/sql_health.py`; adapter `adapters/sql_health.py` (pyodbc, ODBC Driver 18, eight
    read-only SELECTs on DMVs and msdb; Windows auth via gMSA by default, SQL login optional); fake
    `adapters/fake_sql.py`; collector `app/sql_collector.py`.
  - Backup rule changed to `degraded_if_no_backup_in_last_hours` (msdb records only successful
    backups; ASSUMED Q59). New `checks.sql_server.timeout_seconds` (ASSUMED Q40). `sql:` block in the
    environment template. Decision D23.
  - Synthetic query samples in `tests/fixtures/sql/`; `production_disks.json` reproduces Q52 (C: 8.6%
    free -> Degraded). Not run against a real instance yet (A10); the monitoring server needs
    ODBC Driver 18 installed.
  - Committed (`fed1254`), merged into `main` (pull request #2).
- Slice 9 (17 Nov): poll loop, 467 tests passing.
  - `domain/snapshot.py` (pure): expected checks per node, `fold_poll` (worst check, missing check =
    Unknown, flap protection), scoring limited to the environment's nodes (`score(..., component_nodes)`).
  - `app/poller.py`: four collectors in parallel per poll, node states kept between polls, snapshot
    with results, load-balancer results (not scored), node states and score; overlapping polls skipped.
  - `app/wiring.py`: real adapters from configuration; a missing credential makes only that collector
    Unknown. `app/scheduler.py`: APScheduler job per environment, no overlap, missed runs coalesced.
  - `hfm-dashboard` entry point (`--once`, `--env`); library INFO logs lowered; UTC log timestamps.
  - Tests pin the numbers for the application team: one HFM node down 94.67% Amber, Admin Server down
    96% Green, SQL Server down capped 0% Red. Decision D24.
  - Smoke-tested with real adapters against invented hosts: every check Unknown with its reason.
  - Committed (`2deddbb`) on `feature/slice9-poll-loop`; pull request opened 17 Nov.
- Slice 10 (17 Nov): status history, 487 tests passing.
  - Port `ports/history.py`; adapter `adapters/sqlite_history.py` (SQLite, WAL, atomic write per poll,
    schema version check); fake `adapters/fake_history.py`.
  - Poll rows, current node states and confirmed status changes (`domain/snapshot.transitions`, also
    carried in each snapshot for the notice engine). States restored at start-up: "down since" and flap
    counters survive restarts, no spurious transitions. Purge every 6 h after `history_retention_days`.
  - `hfm-dashboard --data-dir <folder>` (default `data/`) and `--no-history`. Decision D25.
  - Smoke-tested: two real runs, states restored, rows written.
  - Decided 17 Nov (D26): URL probe failures that only show the host is unreachable from the
    monitoring server (DNS, no route, connect timeout, TLS / proxy) are Unknown; refused connections,
    read timeouts and 5xx stay Down. Consequence: a powered-off or isolated server shows Unknown on
    every check and drops out of the score, so slice 12 must warn when a node stays Unknown.
  - Committed (`1025bdc`, D26 change `563df18`); slices 9 and 10 merged into `main` (pull request #3, `cf6b3ff`).
- Slice 11 (17 Nov): disk space and event log checks, 537 tests passing.
  - Port `ports/host_health.py`; adapter `adapters/winrm_host_health.py` (one read-only script per host:
    local volumes, System log crash / unexpected-restart events, service display names); fake
    `adapters/fake_host_health.py`; collector `app/host_collector.py`; poller runs it as a fifth collector.
  - rules.yaml: `checks.disk` (Degraded < 10%, Down < 3%) and `checks.event_log` (60 min; crash IDs
    7031/7034/7023/7024, restart IDs 6008/41), `disk` and `event_log` on every enabled component
    (ASSUMED Q60). WinRM transport shared in `adapters/winrm_runner.py`. Decision D27.
  - With the production disk levels (Q52) the score is 88% Amber (SQL Server and SQL Agent Degraded).
  - Access: the monitoring account needs Event Log Readers on every server (add to the A07 request).
  - Committed (`8b30909`), merged into `main` (pull request #4, `8ed1415`).
- Slice 12 (17 Nov): notice engine, 585 tests passing.
  - `domain/notices.py` (pure): per-component state machine - first notice (15 min, 5 in close periods),
    reminders (30), one escalation (60), recovery; maintenance suppression with timer restart at window
    end; root-cause grouping under a fully Down hard dependency; 'cannot monitor' warning for nodes
    Unknown 15 min (D26); close calendar (first 7 / last 2 business days of each month, extra dates).
  - New rules keys `notices.notify_on_partial_outage: true` and `warn_when_unknown_after_minutes: 15`
    (ASSUMED Q61); `require_acknowledgement` must stay false for now.
  - `app/notice_tracker.py`: runs the engine per poll, restores/saves notice states (no repeat first
    notice after a restart), logs every notice with delivery outcome; `ports/maintenance.py` (no windows
    until the dashboard). History database schema 2 (version-1 files upgraded automatically).
  - Notices appear in snapshots and as `NOTICE` lines in the log; nothing is emailed yet (slice 13).
    NONPROD notices are logged only (`notices_enabled: false`). Decision D28.
  - Deployment note: rules.yaml must be updated with the code (new keys are required; an outdated file
    is refused at start-up - seen in the smoke test).
  - Committed (`9ae8493`), merged into `main` (pull request #5, `128002b`).
- Slice 13 (17 Nov): notice emails, 642 tests passing.
  - `domain/notice_text.py` (pure): subject, body (since / duration UTC, nodes with host and reason,
    grouped downstream components, close-period note, restart guidance) and recipients.
  - `config/owners.template.yaml` -> `owners.yaml` on the server (git-ignored): owners, managers (copied once
    escalated), default, monitoring team ('cannot monitor'). Missing file: service runs, notices logged as
    'owner list missing'. Invalid file: start refused.
  - `adapters/smtp_mail.py` (relay, port, STARTTLS, From from `environments.yaml notices`; no login);
    `app/notice_mailer.py` wired as the tracker's delivery. New keys: rules `notices.restart_order`
    (CONFIRMED Q35) and `smtp_timeout_seconds` (ASSUMED A13); environments `notices.smtp_port`
    (placeholder), `starttls`, optional `dashboard_url`.
  - `hfm-dashboard --test-email ENV` sends one test message to the monitoring team. Decision D29.
  - Tested with a fake SMTP object and a real smtplib session against a local test server.
  - Real sending needs the owner list (Q32 / A04) and relay access (A13).
  - Committed (`1645f41`), merged into `main` (pull request #6, `3d2ba95`).
- Dashboard mockup (17 Nov): clickable canvas with desktop, tablet and phone widths and sample
  scenarios; layout agreed by the user. Design-tool export of the desktop view kept as a reference in
  `docs/mockups/dashboard-desktop/` (not production code; loads web fonts and scripts from the internet).
- Slice 14 (17 Nov): dashboard web app, 687 tests passing.
  - `presentation/dashboard.py` (pure view model: statuses, labels, order, durations, banners);
    `/api/v1/environments/{env}/dashboard` serves it as JSON (contract 1, `docs/ui.md`).
  - `web/app.py` (FastAPI): page per environment with cell detail (`?sel=`), self-refresh every poll,
    `/healthz`; logic-free Jinja templates and a CSS-variable theme (dark default, light toggle) following
    the mockup; fluid down to phone width. `--ui-dir` overrides templates/static without code changes.
  - Security: CSP 'self' only, no inline styles/scripts, no external resources, escaped output, static
    files confined, no API docs. Times shown in the viewer's local time.
  - Runs in the service (uvicorn thread); `monitoring.dashboard_bind` / `dashboard_port` placeholders in
    the environment template; `--no-web`. Read-only: maintenance entry comes with login (slice 15).
  - Tested end to end with a real uvicorn server on localhost while polling. Decision D30.
  - Committed (`6013024`), merged into `main` (pull request #7, `c60ca9f`).

- Slice 17 (19 Nov): Windows service packaging, 742 tests passing.
  - Service `HfmAvailabilityMonitor` hosted with pywin32 (`adapters/windows_service.py`); body in
    `app/service_host.py` (runs the normal monitor loop with a stop event, testable without Windows'
    service manager). Registered command = base Python `-I -S service_boot.py <venv site-packages>
    <absolute folders>`, because a venv's python.exe is only a launcher (child process).
  - Requested stop = clean (running poll may finish within `stop_timeout_seconds`); start-up refused
    (configuration) = stopped with an error, not restarted; crash = Windows recovery restarts it.
    A dashboard that cannot bind its port now ends the monitor (exit 1) instead of polling without it.
  - Logs: `app/logs.py`, `<log-dir>/hfm-dashboard.log`, UTC timestamps, rotated 00:00 UTC; poll
    summaries go to the log; start / stop / failures also to the Application event log.
  - Operator command `hfm-service check | install | status | uninstall` (`tools/service_cli.py`,
    port `ports/service_control.py`, fake for tests): install refuses unless configuration is valid and
    the exact command line passes `--check`; sets automatic delayed start, gMSA account, recovery
    actions (`sc.exe failure`), event log source.
  - New rules block `monitor_service` (restart delays 60/120/300 s, reset 24 h, stop timeout 90 s, logs
    kept 30 days; ASSUMED Q62). Decision D31. Runbook `docs/service_install.md`.
  - Verified here: the registered command line in `--check` mode (base interpreter, isolated) loads the
    venv, pywin32 and configuration; the service body runs and stops the real loop.
  - Smoke test 19 Nov (user's workstation, elevated, LocalSystem, invented hosts, dashboard on
    localhost) - all passed: install with recovery actions; start, dashboard listening, polls logged
    (132 polls over ~3 h 20 min), `/healthz` 200; clean stop ("service stopped"); process killed ->
    Windows restarted it after ~70 s; invalid maintenance.yaml -> start-up refused, event 7024, not
    restarted; uninstall. pywin32 hosting with the base interpreter works, so the WinSW fallback (D31)
    is not needed. Still to see on the real server: running as the gMSA (logon right, folder access).
  - Committed (`b67337f`), merged into `main` (pull request #9, `b7a284a`).
- Slice 18 (19 Nov): interim maintenance windows file, 768 tests passing.
  - `config/maintenance.template.yaml` -> `maintenance.yaml` on the server (git-ignored): environment,
    optional component, start/end with a zone (UTC inside), reason. `domain/maintenance_file.py` (model,
    checks), `config/maintenance_loader.py`, `adapters/file_maintenance.py` behind the existing
    `MaintenanceCalendar` port; wired into the notice engine and the dashboard.
  - Re-read on the next poll after an edit; invalid at start = start refused; invalid edit = previous
    windows kept, error logged once; missing file = no windows. `hfm-service check` validates it (and
    owners.yaml) too.
  - New rules keys `maintenance.windows_file` and `max_window_hours: 72` (ASSUMED Q63). Decision D32.
  - Committed (`970988b`, mockup move `656f9e8`), merged into `main` (pull request #10, `789b372`).
- Slice 19 (23 Nov): interim NONPROD-only operation with a domain user service account, 794 tests passing.
  - `hfm-service install --account DOMAIN\name --ask-password`: password prompted twice (not echoed),
    asked only after the self-check passed, handed to the service manager, never printed, logged or in
    `repr`. An ordinary user account without `--ask-password` is refused (error 1069 otherwise);
    `--ask-password` for a gMSA / sMSA / LocalSystem is refused. Every named account is granted
    'Log on as a service' locally before anything is registered (a mistyped account installs nothing).
    Port `ServiceControl.grant_service_logon` (pywin32: LsaAddAccountRights); fake records it. Decision D33.
  - `load_balancer` optional per environment: left out = no load-balancer probes, dashboard note "No
    load balancer configured for this environment"; masking copes without it. The template leaves it
    out for NONPROD. A NONPROD-only `environments.yaml` is valid (test). Decision D34.
  - Runbook `docs/service_install.md`: "Which account" (managed vs ordinary user), domain sign-in
    prerequisite, `{{MONITOR_ACCOUNT}}` placeholder, NONPROD secret example, password change (section 9),
    switching to the managed account, "Interim: NONPROD only", new troubleshooting rows. Query Q64.
  - Found on the server 23 Nov: `Test-ADServiceAccount` / `Install-ADServiceAccount` failed ("server
    has rejected the client credentials", then "object could not be found") because the account given
    is an ordinary user, not a managed account; `Invoke-Command -Credential` to a NONPROD node with
    that account listed the HFM services (WinRM path and rights fine for that node).
  - Committed (`2c552c4`), merged into `main` (pull request #12); offline runbook pull request #13;
    release `v0.1.0` with an offline wheelhouse.
- Server run 24 Nov (NONPROD, real servers, first time): PyPI access granted, `pip install .` worked.
  `--ask-password` could not be used: the hidden prompt shows a blank line in ISE, and the plain console
  of the user's remote session takes no typing (paste only). Workaround: install without `--account`,
  then set the account and password in services.msc (grants Log on as a service). Service running,
  polls logged, dashboard served. All eight ports open from the monitoring server. Findings:
  - WinRM checks on every node "not reachable (ConnectionError)" with correct settings. First suspected
    a proxy from the service account's settings (fixed anyway by D35, below); the real cause was found
    after it: see the evening findings.
  - HFM Web `/hfmadf/` answers HTTP 500 directly (Workspace and FR Web 200): probe path or a real HFM
    Web error - to confirm whether users can work, then pick a path answering 200 / 302.
  - WebLogic and SQL Unknown: credentials / rights not received yet (A09, A10).
- Fix (24 Nov, D35): no proxy for WinRM, URL probes and WebLogic REST; tests fail without the fix,
  798 tests passing. Committed (`4c9b031`), merged into `main` (pull request #14, `494f1ee`), version 0.1.1.
- Server findings 24 Nov evening (after 0.1.1):
  - Root cause of the WinRM failures: Python had been installed "for me only" in the admin's profile.
    The service account cannot read it, so the account change in services.msc never took effect and the
    service kept running as LocalSystem (no WinRM rights on the nodes). Fixed on the server: Python 3.12
    for all users, venv recreated, `pip install .`, service reinstalled, account set in services.msc.
  - Diagnosis: a pypsrp test script run as yourself gives 401 (no rights - expected), run signed in as
    the service account gives OK. WinRM checks (services, disk, event log) now Up on all three nodes.
  - SQL: the SQL team created a SQL login (not the AD account): `sql.auth: sql` and secret
    `HFM_MON_NONPROD_SQL_*` in the service's registry Environment value. A first script glued username and
    password into one value (empty list in PowerShell); corrected merge-safe script now in runbook step 6.
    Then "SQL Server not reachable": ODBC "certificate chain ... not trusted" (self-signed) ->
    NONPROD `trust_server_certificate: true`; PROD question Q65. SQL Server now Up.
  - State: NONPROD 85% Amber. Open: WebLogic (Monitor user, A09) and HFM Web HTTP 500 at `/hfmadf/`
    (user to ask whether HFM works for users; then choose a probe path answering 200 / 302).
- Slice 20 (24 Nov): install hardening, 805 tests passing.
  - `hfm-service check` / `install` refuse an interpreter, the monitor code or a config / data / log
    folder inside the user profiles folder (registry ProfileList), before anything runs;
    `--allow-user-profile` for workstation tests only. Decision D36. Verified against this workstation's
    per-user Python (refused; accepted with the override).
  - Runbook: Python "for all users" with a check command (step 1); step 6 rewritten - secret names table
    (WebLogic, SQL login), merge-safe script with a names-only check, service restart only, SQL
    certificate section; step 7 - profile refusal, services.msc route when the password prompt does not
    work; troubleshooting rows (profile Python, service left on LocalSystem, WinRM 401, blank prompt,
    secret not set, SQL certificate, SQL login failed). Template comment on `trust_server_certificate`.
    Query Q65 (PROD SQL certificate).
- Slice 21 (8 Dec): certificate validity check, 943 tests passing (scope decided Q66, decision D37).
  - `domain/certificates.py` (pure): which certificates exist per environment (from existing settings,
    no new host names or keys), host-name matching, evaluation (Up / Degraded within 30 days /
    `expired_status` / Down for not yet valid, untrusted, wrong name / Unknown when unreadable).
  - Port `ports/certificates.py`; adapter `adapters/tls_certificate.py` (TLS handshake read with
    verification off, then a trust check against the Windows store; STARTTLS for the relay; SQL Server
    certificate over WinRM from its network settings and the machine store); fake; collector
    `app/certificate_collector.py` (read once a day, re-evaluated every poll, failed reads retried
    after 15 min). Poller runs it as a sixth collector; wired always in the service.
  - rules.yaml: `checks.certificate` and `notices.certificate_*` keys (CONFIRMED / ASSUMED Q66);
    `certificate:<name>` checks on the components (load_balancer on OHS, weblogic_admin on the Admin
    Server, sql_server on SQL Server, managed_server on the three web components, winrm on every
    component). Endpoints without TLS are not expected (NONPROD today: SQL Server, WebLogic Admin if
    https, relay).
  - Certificate notices (`domain/certificate_notices.py`): expiring (weekly, daily in the last 7 days),
    invalid (managers copied, daily), renewed; owners.yaml `certificates:` with fallback to the
    components' owners, relay to the monitoring team. States saved with the notice states.
  - Dashboard: certificates panel, check label in the cell detail, notice labels; JSON contract
    fields `certificates[]`, `certificates_note` (docs/ui.md). `--once` output lists certificates not Up.
  - Runbook: prerequisites (root certificates in the machine store), owners.yaml, troubleshooting rows.
  - Smoke-tested with the real adapters against invented hosts (one poll, clean Unknown reasons).
    Not run against a real endpoint yet: next server visit.
  - Version 0.2.0 (`cryptography` now a direct dependency). Sketch committed `86142c9` (pull request
    #16); slice committed `65d20e0`, merged into `main` (pull request #17, `e71fe55`).
  - Q66 follow-up 8 Dec (user): the SMTP relay stays reported, not scored; reminder timings confirmed
    (every 7 days, daily in the last 7 days and while invalid). rules.yaml basis comments changed to
    CONFIRMED, query log updated (`772aca0` on `docs/q66-confirmations`, pull request to merge).

- Server findings 16 Dec (NONPROD): certificates panel shows SQL Server and the SMTP relay (relay
  Unknown: its host name does not resolve; accepted for now, A13).
  - HFM Web HTTP 500 explained: `/hfmadf/` serves the default page `index.jsp`, which contains Java code
    the server's JSP engine refuses ("not allowed in ojsp.next mode"), so it fails on every request.
    Older access logs show 200 on `/hfmadf/faces/hfm.jspx`; without a login it answers 307 = Up (Q54).
  - Template probe paths (direct and load balancer, all environments) changed to that page. Merged
    (pull request #19, `197ab45`) and set in environments.yaml on the server: score 100% (reported by the user).
    Still to do: check the redirect target; test the path on PROD; confirm with a user that HFM opens.
  - WebLogic login for NONPROD set up (A09, reported by the user).

### Git
- Slices 1-14 and 17-21 plus the D35 fix are in `main` (latest merge: pull request #17, `e71fe55`,
  8 Dec). Open: `docs/q66-confirmations` (comments and docs only). Merges use merge
  commits so each slice commit stays visible.
- Each new slice branches off `main` and merges back after review. Commit only after review.
- No GitHub CLI on this workstation: pull requests are opened from a pre-filled compare link.

### In progress
- Build 1 (data collectors), planned 2-6 Nov (running late).
- Waiting for server access (A06-A08, or permitted development access in the client environment).
  Then run `hfm-check-services --env NONPROD --record <dir>` there, review the masked files and bring
  them back for `tests/fixtures/winrm/`.
- Q53 (how Unknown nodes are scored) and Q54 (healthy HTTP codes) waiting for the application team.
- Q55 (production secret store) open with infrastructure / security; Q56 (non-prod WebLogic names) assumed.
- Q57 (how a load-balancer probe failure counts) open with the application team, high priority;
  Q58 (managed-server scheme for direct probes) assumed. Q59 (backup check / schedule) assumed.
- Q60 (disk / event log thresholds, and whether low disk lowers every component on a server) assumed.
- Q61 (notice rules: partial outages notify, Unknown warning, close calendar, grouping) assumed, high priority.
- Dev environment note: on this workstation Python 3.12 and git are not on PATH in new shells; use
  `.venv\Scripts\python` and the full git path, or fix PATH / turn off the Store python alias.

### Slice 15 deferred (decided 17 Nov)
HTTPS, Windows/AD login (viewer/admin groups) and the maintenance-window entry form wait until their
inputs exist: AD group names, a TLS certificate for the dashboard, confirmation the monitoring server
is domain-joined. Consequences and mitigations until then:
- The dashboard is plain HTTP without login (read-only, but shows status and host names). Set
  `monitoring.dashboard_bind: localhost`, or allow only trusted admin machines in the firewall.
  HTTPS + Windows login is a stated requirement: needed before go-live on 30 Nov, or accepted
  explicitly as a shadow-mode-only gap.
- Sharing the dashboard URL with others (advice given 8 Dec; no code change needed): on the
  monitoring server set `monitoring.dashboard_bind` to `0.0.0.0` (or the server's own address) and
  `dashboard_port`; add an inbound Windows Firewall rule for that port limited with `-RemoteAddress`
  to the trusted admin / application-team subnets; restart the service; check
  `http://<monitor host>:<port>/healthz` from another machine (failing only from outside = a network
  firewall between subnets, request to infrastructure); share `http://<monitor host>:<port>/env/<ENV>`
  (a DNS name or alias, not the address). Optional: the same URL in `notices.dashboard_url` puts the
  link into notice emails. Real names and ports only in environments.yaml on the server.
- Maintenance windows cannot be entered on the dashboard. Mitigation in place (slice 18): the
  monitoring team writes them into `config/maintenance.yaml` on the server (process to agree, Q63).

### Slice 21 design: certificate validity check (scope decided Q66; built 8 Dec, see Completed)
Raised in a discussion with the user: check that TLS certificates are valid and warn before they expire.
Decided 8 Dec (Q66): every TLS endpoint, warn 30 days ahead, counted in the stability score, owner and
notice recipients configured per certificate.

Today (no change yet): every TLS connection verifies the certificate against the Windows store (URL
probes, WebLogic REST, SMTP STARTTLS, WinRM if SSL; SQL Server only where `trust_server_certificate:
false`). Gaps:
- No early warning: an expiring certificate is seen only once a connection fails.
- A failure is Unknown ("TLS / certificate problem", D26), so it drops out of the score and only
  raises the 'cannot monitor' warning after 15 min.
- The per-node probes go straight to the managed servers over http (Q58), so they never see the
  certificate users get from the load balancer / OHS. There is no PROD load balancer URL yet (Q17).

Design:
- New check type `certificate`, read-only, run once a day per endpoint (own scheduler job, not every
  poll); the last result is folded into every poll like any other check.
- Fetch: a TLS handshake with verification off, so that an expired or untrusted certificate can still
  be read, then a separate check against the Windows store (truststore) for trust and host name.
  Parse with `cryptography` (already installed via pypsrp; becomes a direct dependency). Read: not
  after / not before (UTC), subject and SAN, issuer, trusted yes/no, host name matches yes/no.
- Endpoints and where each one is scored (component / nodes in rules.yaml, same pattern as
  `url_probe:<name>`; an environment may leave an endpoint out, then it is not expected):
  | Certificate | Read by | Scored on |
  |---|---|---|
  | `certificate:user_url` (load balancer / OHS URL) | https handshake | `ohs_load_balancer`, both web nodes |
  | `certificate:weblogic_admin` | https handshake | `admin_server`, web node 1 |
  | `certificate:<probe>` (managed servers, only if `url_probes.scheme: https`, Q58) | same port as the probe | the probe's component and node |
  | `certificate:sql_server` | WinRM on the DB node, read-only (registry `SuperSocketNetLib` thumbprint + `Cert:\LocalMachine\My`); TLS sits inside the TDS pre-login, so a plain handshake does not work | `sql_server`, DB node |
  | `certificate:winrm` (only if `winrm.use_ssl: true`) | https handshake per node | every component on that node (like `disk`) |
  | `certificate:smtp_relay` | STARTTLS | no HFM component: proposed shown and noticed but not scored (to confirm) |
- Status: valid and more than 30 days left = Up; 30 days or less = Degraded; expired, not yet valid,
  untrusted or host-name mismatch = Down; endpoint unreachable = Unknown (as D26).
- Scoring consequences (to tell the application team):
  - A certificate inside 30 days makes its nodes Degraded, so the score drops (Amber) for up to 30
    days until it is renewed.
  - An expired user-URL certificate makes both OHS nodes Down: hard-dependency cap, overall 0% Red.
    That is right, because browsers block every user.
  - An expired SQL Server certificate also caps at 0%, because `sql_server` is a hard dependency.
    Proposed key `expired_status` (default `down`) so that this can be set per endpoint if HFM keeps
    working with it.
- rules.yaml `checks.certificate` (CONFIRMED Q66 for scope / 30 days / relay unscored / reminders, ASSUMED Q66 for the rest):
  `degraded_if_expires_within_days: 30`; `expired_status: down`; `check_interval_hours: 24`;
  `timeout_seconds: 10`; `remind_every_days: 7` and `remind_daily_within_days: 7`; and
  `certificate:<name>` added to the components' `checks` lists.
- Owners and notices (configurable, Q66): owners.yaml gets a `certificates:` section, certificate
  name -> owners (and optional managers). If a certificate is not listed, the owners of its scored
  component get the notice; for the relay, the monitoring team. Certificate notices are sent even
  though `notify_on_degraded` is false: first notice on entering the 30-day window, reminders as
  above, escalation to managers when expired, recovery notice when a new certificate is found. Body:
  endpoint (placeholder name), expires on (UTC), days left, issuer, subject, what failed.
- environments.yaml (template): `certificates:` per environment, name -> target by reference to
  existing keys (`load_balancer.url`, `weblogic.admin_url`, `sql`, `winrm`, `notices.smtp_relay`) - no
  new host names, placeholders only; cross-checked against rules.yaml at start-up (hard rule 6).
- Dashboard: certificate panel (endpoint, expires on, days left, issuer, status) plus the usual cell
  status on the scored component.
- Code: port `ports/certificates.py`; adapters `adapters/tls_certificate.py` (handshake / STARTTLS)
  and a WinRM script for the SQL certificate; fakes; collector `app/certificate_collector.py`; domain
  `CertificateObservation` -> evaluation (pure, days left from the poll time in UTC); notice engine
  extension for certificate notices.
- Tests: certificates generated in the tests (invented `*.example.test` names): valid, 31 / 30 / 0
  days left, expired, not yet valid, self-signed / untrusted, host-name mismatch; a local TLS test
  server (also STARTTLS); scoring cases (Degraded node share, user-URL cap, SQL cap, `expired_status`);
  notice timings and owner fallback; one test for every new rules.yaml / owners.yaml key.
- Still needed: Q17 (PROD load balancer URL), Q65 (PROD SQL certificate), certificate owners for
  owners.yaml on the server; confirm the relay exception. Size estimate: 2-3 days.

### Next steps (resume here)
1. NONPROD on the monitoring server (running as the AD account, 100% on 16 Dec; HFM Web path, SQL login
   and WebLogic login done): confirm on the dashboard that no node is Unknown (Unknown nodes are left
   out of the score, Q53). Possible follow-up: `hfm-service` password entry
   that works without a console (ISE, paste-only sessions) - offered, not started. Then
   shadow mode prep: owners.yaml with the monitoring team only, agree the maintenance process (Q63).
   Ask the client Q64 (permanent account, password expiry) and when production access comes.
2. Decide Q55 (secret store) before go-live; until then the WebLogic secret sits in the service's
   registry Environment value (readable by local users).
3. When masked outputs arrive: add them to `tests/fixtures/` (winrm, weblogic, sql) and run the parse
   tests against them; fix an adapter if the real output differs from the synthetic format.
4. Slice 16: login probe (Playwright) once the test user exists (A11 / Q20); decide first how a failed
   login step (page loads, login rejected) is scored - not covered by rules.yaml yet.
5. Slice 15: HTTPS, AD login, maintenance form - when its inputs arrive (see above).
5a. Slice 21 merged (0.2.0, `e71fe55`): on the server, deploy with the new rules.yaml, check
    the certificate panel for NONPROD (SQL Server certificate: self-generated or configured?), import
    missing root certificates if any show "not trusted". Tell the application team the scoring
    consequences (Amber up to 30 days before expiry; expired user-URL / SQL certificate caps at 0%).
    Confirmed 8 Dec: relay reported, not scored; reminder timings (7 / 1 / 7 days) as built.
6. Tell the application team: with the assumed weights (Q26) one HFM node down = 94.67% Amber, Admin
   Server down = 96% Green; today's production disk levels (Q52) start the score at 88% Amber.
7. Chase high-priority answers: Q57 (load-balancer probe scoring), Q61 (notice rules, esp. whether one
   node down emails owners), Q32 (owner list), A13 (SMTP relay).

### Server inputs to fill on the monitoring server (cumulative)
- `environments.yaml` from the template: hosts, ports, `winrm`, `weblogic` (admin URL), `url_probes`,
  `sql`, `notices` (relay, port, from), `monitoring` (monitor host, dashboard bind and port).
- `owners.yaml` from `owners.template.yaml` once the owner list exists (Q32); certificate owners under
  `certificates:` (Q66).
- Root certificates of the internal CA in the monitoring server's machine store (certificate trust, D37).
- `maintenance.yaml` from `maintenance.template.yaml` when planned work is announced (optional).
- Secrets as environment variables until Q55 (e.g. `HFM_MON_PROD_WEBLOGIC_USERNAME` / `_PASSWORD`).
- Monitoring account: WinRM read access and Event Log Readers on every server (A07), WebLogic Monitor
  role (A09), SQL VIEW SERVER STATE + msdb read (A10). ODBC Driver 18 on the monitoring server.
- Always deploy `config/rules.yaml` together with the code (new keys are required at start-up).
- 23 Nov: the monitoring server cannot reach PyPI (SSL error on `pip install .`): install offline from
  a wheelhouse built on the workstation (runbook step 3b; verified here with `--no-index` into a
  fresh venv). Offline: `--force-reinstall` is needed only to reinstall the same version (now 0.2.0).
- Python 3.12 for all users on the monitoring server; service account (gMSA planned, interim domain
  user with `--ask-password`, D33) - install grants Log on as a service; install steps in
  `docs/service_install.md`. Shadow mode: owners.yaml lists only the monitoring team.

## Decisions pending
- A12: application team to confirm architecture option A (direct polling) in writing.

## Access and inputs still open (blocks running against production, not the build)
| Item | Action / query |
|---|---|
| Monitoring server (VM) | A06 - provided 19 Nov |
| Read-only gMSA with WinRM rights + firewall rules | A07, A08 - interim: domain user account, NONPROD only (D33, Q64); production access delayed |
| WebLogic read-only monitor user | A09 - NONPROD done; PROD open |
| SQL Server read-only login (VIEW SERVER STATE, msdb read) | A10 - NONPROD done (SQL login, 24 Nov); PROD open |
| Test user for the login probe | A11, Q20 |
| Production load balancer URL | Q17 |
| Component owner list | A04, Q32 |
| SMTP relay access | A13 |
| Month-end close dates | Q46 |
Requests for the monitoring server and WinRM access have been drafted for the infrastructure team.

## Issues raised with other teams
- Q52: production SQL Server C: drive 8.6% free (below the 10% Degraded threshold); data drive 11.6%;
  SQL Server Agent set to Manual start.
- Q50: HFM web services route only to web node 2.
- Q51: HFM nodes 2 and 3 run in a different time zone.

## Build approach until access arrives
- Build and test every collector against fakes and the masked sample data.
- Where permitted, test Windows checks against the development servers.
