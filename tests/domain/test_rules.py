"""rules.yaml validation: the program must refuse to start on an invalid file (hard rule 6)."""

import pytest
from pydantic import ValidationError

from hfm_dashboard.domain.rules import Rules


def invalid(rules_dict, match):
    with pytest.raises(ValidationError, match=match):
        Rules.model_validate(rules_dict)


def test_synthetic_rules_are_valid(rules_dict):
    Rules.model_validate(rules_dict)


class TestUnknownAndMissingKeys:
    @pytest.mark.parametrize(
        "path",
        [(), ("checks",), ("checks", "windows_service"), ("scoring",), ("scoring", "bands"),
         ("components", "db"), ("notices",), ("collection",), ("environments", "PROD")],
    )
    def test_unknown_key_rejected_everywhere(self, rules_dict, path):
        target = rules_dict
        for key in path:
            target = target[key]
        target["typo_key"] = 1
        invalid(rules_dict, "typo_key")

    @pytest.mark.parametrize(
        ("section", "key"),
        [("scoring", "hard_dependency_cap_pct"), ("scoring", "unknown_nodes"),
         ("scoring", "node_points"), ("checks", "confirm_down_after_consecutive_failures"),
         ("notices", "first_notice_after_minutes")],
    )
    def test_required_key_missing(self, rules_dict, section, key):
        del rules_dict[section][key]
        invalid(rules_dict, key)

    def test_no_components(self, rules_dict):
        rules_dict["components"] = {}
        invalid(rules_dict, "components")

    def test_no_enabled_components(self, rules_dict):
        for comp in rules_dict["components"].values():
            comp["enabled"] = False
        invalid(rules_dict, "no enabled components")

    def test_component_without_nodes(self, rules_dict):
        rules_dict["components"]["db"]["nodes"] = []
        invalid(rules_dict, "nodes")

    def test_duplicate_node(self, rules_dict):
        rules_dict["components"]["lb"]["nodes"] = ["web1", "web1"]
        invalid(rules_dict, "unique")


class TestWeights:
    @pytest.mark.parametrize("weight", [0, -1, 101])
    def test_weight_out_of_range(self, rules_dict, weight):
        rules_dict["criticality_weights"]["low"] = weight
        invalid(rules_dict, "out of range")

    def test_undefined_criticality(self, rules_dict):
        rules_dict["components"]["admin"]["criticality"] = "medium"
        invalid(rules_dict, "criticality 'medium' not in criticality_weights")

    def test_weight_of(self, rules):
        assert rules.weight_of("db") == 3
        assert rules.weight_of("admin") == 1


class TestScoringSection:
    @pytest.mark.parametrize("pts", [{"up": 100, "degraded": 50, "down": 60},
                                     {"up": 40, "degraded": 50, "down": 0},
                                     {"up": 120, "degraded": 50, "down": 0}])
    def test_node_points_invalid(self, rules_dict, pts):
        rules_dict["scoring"]["node_points"] = pts
        invalid(rules_dict, "node_points")

    def test_bands_out_of_order(self, rules_dict):
        rules_dict["scoring"]["bands"] = {"green_min_pct": 60, "amber_min_pct": 70}
        invalid(rules_dict, "amber_min_pct")

    @pytest.mark.parametrize("cap", [-1, 101])
    def test_cap_out_of_range(self, rules_dict, cap):
        rules_dict["scoring"]["hard_dependency_cap_pct"] = cap
        invalid(rules_dict, "hard_dependency_cap_pct")

    @pytest.mark.parametrize(("key", "value"), [("multi_node_mode", "best_node"),
                                                ("overall", "minimum"),
                                                ("unknown_nodes", "count_as_up")])
    def test_unsupported_modes(self, rules_dict, key, value):
        rules_dict["scoring"][key] = value
        invalid(rules_dict, key)


class TestCheckReferences:
    def test_unknown_check_type(self, rules_dict):
        rules_dict["components"]["db"]["checks"] = ["ping"]
        invalid(rules_dict, "unknown check 'ping'")

    def test_url_probe_needs_known_probe(self, rules_dict):
        rules_dict["components"]["app"]["checks"] = ["url_probe:nope"]
        invalid(rules_dict, "url_probe:nope")

    def test_url_probe_without_name(self, rules_dict):
        rules_dict["components"]["app"]["checks"] = ["url_probe"]
        invalid(rules_dict, "probe name")

    def test_argument_on_plain_check(self, rules_dict):
        rules_dict["components"]["db"]["checks"] = ["windows_service:x"]
        invalid(rules_dict, "takes no argument")

    def test_state_in_two_buckets(self, rules_dict):
        rules_dict["checks"]["windows_service"]["degraded"] = ["Running"]
        invalid(rules_dict, "Running")

    def test_confirm_down_must_be_positive(self, rules_dict):
        rules_dict["checks"]["confirm_down_after_consecutive_failures"] = 0
        invalid(rules_dict, "confirm_down_after_consecutive_failures")


class TestHardRulesEnforced:
    def test_auto_restart_must_stay_false(self, rules_dict):
        rules_dict["notices"]["auto_restart"] = True
        invalid(rules_dict, "auto_restart")

    def test_times_must_be_utc(self, rules_dict):
        rules_dict["collection"]["store_times_in"] = "local"
        invalid(rules_dict, "store_times_in")

class TestWindowsServiceTimeout:
    def test_must_be_below_poll_interval(self, rules_dict):
        rules_dict["checks"]["windows_service"]["timeout_seconds"] = 60   # poll interval is 60
        invalid(rules_dict, "below collection.poll_interval_seconds")

    def test_must_be_positive(self, rules_dict):
        rules_dict["checks"]["windows_service"]["timeout_seconds"] = 0
        invalid(rules_dict, "timeout_seconds")

    def test_required(self, rules_dict):
        del rules_dict["checks"]["windows_service"]["timeout_seconds"]
        invalid(rules_dict, "timeout_seconds")

    def test_shipped_value(self, repo_rules):
        assert repo_rules.checks.windows_service.timeout_seconds == 20   # ASSUMED Q40


class TestWeblogicTimeout:
    def test_must_be_below_poll_interval(self, rules_dict):
        rules_dict["checks"]["weblogic_server"]["timeout_seconds"] = 60
        invalid(rules_dict, "weblogic_server.timeout_seconds must be below")

    def test_required(self, rules_dict):
        del rules_dict["checks"]["weblogic_server"]["timeout_seconds"]
        invalid(rules_dict, "timeout_seconds")

    def test_shipped_value(self, repo_rules):
        assert repo_rules.checks.weblogic_server.timeout_seconds == 20   # ASSUMED Q40


class TestSqlServerTimeout:
    def test_must_be_below_poll_interval(self, rules_dict):
        rules_dict["checks"]["sql_server"]["timeout_seconds"] = 90
        invalid(rules_dict, "sql_server.timeout_seconds must be below")

    def test_shipped_values(self, repo_rules):
        assert repo_rules.checks.sql_server.timeout_seconds == 20                 # ASSUMED Q40
        assert repo_rules.checks.sql_server.degraded_if_no_backup_in_last_hours == 24   # ASSUMED Q59

    def test_old_backup_key_rejected(self, rules_dict):
        rules_dict["checks"]["sql_server"]["degraded_if_backup_failed_in_last_hours"] = 24
        invalid(rules_dict, "degraded_if_backup_failed_in_last_hours")



class TestMonitorService:
    """rules.yaml monitor_service: the monitor's own Windows service (slice 17, ASSUMED Q62)."""

    def test_repo_values(self, repo_rules):
        ms = repo_rules.monitor_service
        assert ms.restart_after_failure_seconds == [60, 120, 300]
        assert ms.reset_failure_count_after_hours == 24
        assert ms.stop_timeout_seconds == 90
        assert ms.log_keep_days == 30

    def test_required(self, rules_dict):
        del rules_dict["monitor_service"]
        invalid(rules_dict, "monitor_service")

    def test_unknown_key_refused(self, rules_dict):
        rules_dict["monitor_service"]["restart_hfm_services"] = True
        invalid(rules_dict, "restart_hfm_services")

    @pytest.mark.parametrize("delays", [[], [60, 60, 60, 60], [0], [86401]])
    def test_restart_delays_range(self, rules_dict, delays):
        rules_dict["monitor_service"]["restart_after_failure_seconds"] = delays
        invalid(rules_dict, "restart_after_failure_seconds")

    @pytest.mark.parametrize("key", ["reset_failure_count_after_hours", "stop_timeout_seconds", "log_keep_days"])
    def test_positive(self, rules_dict, key):
        rules_dict["monitor_service"][key] = 0
        invalid(rules_dict, key)

    def test_stop_timeout_above_every_check_timeout(self, rules_dict):
        rules_dict["monitor_service"]["stop_timeout_seconds"] = 60   # url_probe timeout is 60
        invalid(rules_dict, "stop_timeout_seconds must be above every check timeout")


class TestCertificateRules:
    """checks.certificate and the certificate notice keys (Q66, D37)."""

    def test_shipped_values(self, repo_rules):
        c = repo_rules.checks.certificate
        assert (c.degraded_if_expires_within_days, c.expired_status, c.expired_status_overrides) == (30, "down", {})
        assert (c.check_interval_hours, c.retry_failed_after_minutes, c.timeout_seconds) == (24, 15, 10)
        n = repo_rules.notices
        assert (n.certificate_reminder_every_days, n.certificate_reminder_every_days_near_expiry,
                n.certificate_near_expiry_days) == (7, 1, 7)

    def test_shipped_components_name_every_scored_certificate(self, repo_rules):
        refs = {r for c in repo_rules.enabled_components().values() for r in c.checks if r.startswith("certificate:")}
        assert refs == {f"certificate:{n}" for n in
                        ("load_balancer", "weblogic_admin", "managed_server", "winrm", "sql_server")}
        assert all("certificate:winrm" in c.checks for c in repo_rules.enabled_components().values())

    @pytest.mark.parametrize("key", ["degraded_if_expires_within_days", "expired_status", "check_interval_hours",
                                     "retry_failed_after_minutes", "timeout_seconds"])
    def test_required(self, rules_dict, key):
        del rules_dict["checks"]["certificate"][key]
        invalid(rules_dict, key)

    @pytest.mark.parametrize("key", ["certificate_reminder_every_days", "certificate_reminder_every_days_near_expiry",
                                     "certificate_near_expiry_days"])
    def test_notice_keys_required(self, rules_dict, key):
        del rules_dict["notices"][key]
        invalid(rules_dict, key)

    def test_unknown_key_refused(self, rules_dict):
        rules_dict["checks"]["certificate"]["warn_days"] = 1
        invalid(rules_dict, "warn_days")

    def test_expired_status_values(self, rules_dict):
        rules_dict["checks"]["certificate"]["expired_status"] = "up"
        invalid(rules_dict, "expired_status")

    def test_override_needs_known_certificate(self, rules_dict):
        rules_dict["checks"]["certificate"]["expired_status_overrides"] = {"mainframe": "degraded"}
        invalid(rules_dict, "unknown certificate")

    def test_timeout_against_poll_interval(self, rules_dict):
        rules_dict["checks"]["certificate"]["timeout_seconds"] = 30
        invalid(rules_dict, "2 x checks.certificate.timeout_seconds")

    def test_stop_timeout_covers_certificate_reads(self, rules_dict):
        rules_dict["checks"]["certificate"]["timeout_seconds"] = 25
        rules_dict["monitor_service"]["stop_timeout_seconds"] = 45
        invalid(rules_dict, "stop_timeout_seconds")

    def test_near_expiry_interval_not_longer(self, rules_dict):
        rules_dict["notices"]["certificate_reminder_every_days_near_expiry"] = 14
        invalid(rules_dict, "near_expiry must not exceed")

    def test_near_expiry_days_inside_window(self, rules_dict):
        rules_dict["notices"]["certificate_near_expiry_days"] = 31
        invalid(rules_dict, "certificate_near_expiry_days")

    def test_unknown_certificate_reference(self, rules_dict):
        rules_dict["components"]["db"]["checks"].append("certificate:mainframe")
        invalid(rules_dict, "needs a certificate")

    def test_smtp_relay_is_not_scored(self, rules_dict):
        rules_dict["components"]["db"]["checks"].append("certificate:smtp_relay")
        invalid(rules_dict, "needs a certificate")

    def test_managed_server_needs_one_url_probe(self, rules_dict):
        rules_dict["components"]["admin"]["checks"].append("certificate:managed_server")
        invalid(rules_dict, "exactly one url_probe")
        rules_dict["components"]["admin"]["checks"].remove("certificate:managed_server")
        rules_dict["components"]["app"]["checks"].append("certificate:managed_server")
        Rules.model_validate(rules_dict)

    def test_sql_server_needs_windows_service(self, rules_dict):
        rules_dict["components"]["app"]["checks"] = ["url_probe:web_login", "certificate:sql_server"]
        invalid(rules_dict, "certificate:sql_server needs a windows_service")
