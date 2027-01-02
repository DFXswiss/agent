"""U-MON assets: schema of the three dashboards and the alert file, the conventions of the infrastructure repository
(provisioning format, folder, interval, states, labels, per-device zero fallback), the placeholder rendering, and the
consistency of every metric and label they use with the metric table of 08-monitoring.md section 3 (ADR-042 name of
the slot total) and with what the runner's textfile renderer (RUN-15) writes."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from agent_monitoring import assets, sample
from agent_monitoring import rules as agent_rules

from agent_hub.coordinator import standstill
from agent_hub.health import restarts
from agent_hub.http import maximum, timing
from agent_runner import threads
from agent_runner.metrics import textfile
from agent_runner.quota.need import Need
from agent_runner.selfcheck import check as selfcheck
from tests.platform import doc_rows

from .conftest import MONITORING, REPO

SPEC = REPO / "docs" / "platform" / "spec" / "08-monitoring.md"
ALERT_TEXT = assets.ALERT_FILE.read_text(encoding="utf-8")
LABELS = {
    "server", "vm", "wg", "session", "state", "direction", "window", "subscription", "cause", "blocker", "__name__",
    "kind", "level", "account", "resource", "type", "endpoint", "outcome", "lane", "device", "identity", "app", "owner",
    "route", "le",  # the histogram of the reads of the core pull requests (ADR-1137 section 7) and its buckets
    "event",
    "method", "statement", "sql",  # the durations of hub requests and statements (08 section 3.1, ADR-1191)
    "hook", "reason", "closed_by",  # the ledger of GitHub's deliveries (08 section 2, ADR-2032 S1)
    "repository", "holder",  # the ages of the mirror's work and the process that does it (08 section 3, ADR-4716)
    "mode", "mountpoint",  # node_exporter's CPU and disk of the host (contracts/changes/VM-SLOTS.md)
}  # fmt: skip

DASHBOARD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["uid", "title", "panels", "templating", "schemaVersion", "time", "refresh", "tags"],
    "properties": {
        "uid": {"type": "string", "pattern": "^agent-platform-[a-z]+$", "maxLength": 40},
        "id": {"type": "null"},
        "schemaVersion": {"type": "integer", "minimum": 39},
        "tags": {"type": "array", "contains": {"const": "agent-platform"}},
        "templating": {
            "type": "object",
            "required": ["list"],
            "properties": {
                "list": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "required": ["name", "type", "query", "datasource"],
                        "properties": {
                            "type": {"const": "query"},
                            "query": {
                                "type": "string",
                                "pattern": r"^label_values\(agent_(runner|hub)_[a-z_]+(\{.*\})?, [a-z]+\)$",
                            },
                            "datasource": {"const": {"type": "prometheus", "uid": "prometheus"}},
                        },
                    },
                }
            },
        },
        "panels": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["id", "title", "type", "gridPos", "datasource", "targets"],
                "properties": {
                    "type": {"enum": ["stat", "timeseries", "table"]},
                    "datasource": {"const": {"type": "prometheus", "uid": "prometheus"}},
                    "gridPos": {
                        "type": "object",
                        "required": ["h", "w", "x", "y"],
                        "properties": {"w": {"maximum": 24}, "x": {"maximum": 23}},
                    },
                    "targets": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "required": ["refId", "expr", "datasource"],
                            "properties": {"datasource": {"const": {"type": "prometheus", "uid": "prometheus"}}},
                        },
                    },
                },
            },
        },
    },
}

_QUERY = {
    "type": "object",
    "required": ["refId", "relativeTimeRange", "datasourceUid", "model"],
    "properties": {"datasourceUid": {"enum": ["prometheus", "__expr__"]}},
}
ALERT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["apiVersion", "groups"],
    "additionalProperties": False,
    "properties": {
        "apiVersion": {"const": 1},
        "groups": {
            "type": "array",
            "minItems": 1,
            "maxItems": 1,
            "items": {
                "type": "object",
                "required": ["orgId", "name", "folder", "interval", "rules"],
                "additionalProperties": False,
                "properties": {
                    "orgId": {"const": 1},
                    "name": {"const": "agent-platform"},
                    "folder": {"const": "Infrastructure"},
                    "interval": {"const": "1m"},
                    "rules": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["uid", "title", "condition", "execErrState", "noDataState", "for", "labels",
                                         "annotations", "data"],
                            "additionalProperties": False,
                            "properties": {
                                "uid": {"type": "string", "maxLength": 40},
                                "title": {"type": "string", "minLength": 1},
                                "condition": {"const": "C"},
                                "execErrState": {"const": "OK"},
                                "noDataState": {"const": "OK"},
                                "for": {"type": "string", "pattern": "^[0-9]+m$"},
                                "labels": {
                                    "type": "object",
                                    "required": ["severity", "component"],
                                    "additionalProperties": False,
                                    "properties": {
                                        "severity": {"enum": ["warning", "critical"]},
                                        "component": {"const": "agent-platform"},
                                    },
                                },
                                "annotations": {
                                    "type": "object",
                                    "required": ["summary", "description"],
                                    "additionalProperties": False,
                                    "properties": {
                                        "summary": {"type": "string", "minLength": 10},
                                        "description": {"type": "string", "minLength": 40},
                                    },
                                },
                                # A, B, C; D and E only for a figure the rule shows (agent_monitoring.rules)
                                "data": {"type": "array", "minItems": 3, "maxItems": 5, "items": _QUERY},
                            },
                        },
                    },
                },
            },
        },
    },
}  # fmt: skip

# The rule table of 08-monitoring.md section 5: (uid, for).
SPEC_RULES = {
    "agent-runner-textfile-absent": "10m",
    "agent-runner-textfile-stale": "5m",
    "agent-runner-capacity-low": "10m",
    "agent-runner-vm-probe-failed": "5m",
    "agent-runner-session-oom": "0m",
    "agent-runner-sync-fatal": "0m",
    "agent-runner-hub-disconnected": "10m",
    "agent-runner-vm-broken": "0m",  # HOT-34
    "agent-runner-outdated-held": "0m",  # PR-5895: the runner counts the hub's bound of one day itself
    "agent-runner-store-pool-timeouts": "0m",  # HOT-42
    "agent-runner-vm-start-failed": "0m",  # HOT-42
    "agent-runner-workvm-steps-failing": "0m",  # 2026-12-02: every step of the work VM passes failed for 27 minutes
    "agent-runner-self-check-failed": "0m",  # the runner restarts itself after one minute of refused probes
    "agent-runner-agent-start-timeout": "0m",  # HOT-42
    "agent-runner-admission-wait": "0m",  # Release 44
    "agent-hub-database-per-task": "30m",  # HOT-37
    "agent-hub-pulls-read-slow": "10m",  # ADR-1137 section 7: the p95 of a read route above the default maximum
    "agent-hub-pulls-read-failing": "15m",  # ADR-1316 P5: more than 5 failed reads of the pull reader in 15 minutes
    "agent-hub-pull-facts-late": "0m",  # follow-up of #2576: the reader measures the wait itself, one is enough
    "agent-hub-coordinator-standstill": "5m",  # ADR-1417: the hub counts 2 and 15 minutes itself; passes may repair it
    "agent-hub-mirror-projector-late": "2m",  # ADR-4716: the projector runs every second
    "agent-hub-mirror-reconciliation-late": "2m",  # ADR-4716: the mirror accepts at most 120 s
    "agent-hub-github-reports-unfolded": "2m",  # ADR-4716: no report waits longer than a minute
    "agent-hub-mirror-process-gone": "10m",  # ADR-4716: longer than a release of the process
    "agent-hub-database-growth": "60m",  # task 01a2699c: a day's growth above the runbook's expected rate
    "agent-hub-data-volume-warning": "10m",  # ADR-111 addendum 2026-12-07
    "agent-hub-data-volume-critical": "5m",  # ADR-111 addendum 2026-12-07
    "agent-hub-github-deliveries-fill-disk": "60m",  # ADR-2032 S0: W4 of ADR-1937, the growth of the deliveries
    "agent-hub-github-hook-unhealthy": "5m",  # ADR-2032 S1: a webhook not compared, failing or with gaps
    "agent-hub-github-deliveries-lost": "0m",  # ADR-2032 S1: a delivery GitHub no longer sends
    "agent-hub-github-redelivery-refused": "0m",  # ADR-2032 S1c: GitHub refused a redelivery of the hub
    "agent-hub-github-redelivery-failing": "0m",  # ADR-2032 S1c: a redelivery of the hub without GitHub's answer
    "agent-runner-reads-slow": "0m",  # HOT-46
    "agent-runner-github-identity-foreign": "0m",  # ADR-628
    "agent-runner-outbox-rejected": "0m",  # HOT-44
    "agent-runner-outbox-backlog": "15m",  # ADR-062: a conflict the hub answers too slowly holds the outbox
    "agent-runner-subscription-unmeasurable": "0m",
    "agent-runner-workvm-unresponsive": "0m",  # HOT-45: the runner counts the two minutes
    "agent-runner-vm-memory": "5m",  # 08 section 1.1
    "agent-runner-vm-disk-low": "5m",  # ADR-539: the guest frees space itself first
    "agent-runner-workvm-boundary": "0m",  # HOT-57: the runner checks every minute itself
    "agent-runner-workvm-volume": "2m",  # HOT-25: the runner tries to mount it back every 10 s first
    "agent-runner-guest-memory-high": "15m",  # HOT-55
    "agent-runner-guest-memory-growing": "30m",  # HOT-55: the lowest value of an hour against two hours earlier
    "agent-runner-threads-high": "5m",  # 2026-12-02: the thread leak of the runner daemon
    "agent-runner-memory-high": "15m",  # 2026-12-04: a runner of 5.8 GiB stalled its event loop
    "agent-runner-loop-stalls": "5m",  # 2026-12-04: 329 stalls within 25 minutes
    "agent-runner-github-quota-low": "0m",  # HOT-52
    "agent-runner-task-wipe-failed": "0m",  # ADR-776: the runner retries at least hourly; the window is two hours
    "agent-runner-hub-unreachable": "0m",  # c92f3ca0: the runner counts the seconds itself
    "agent-hub-device-start-failing": "0m",  # E-78 point 6: the hub counts the window itself
    "agent-hub-device-prompts-late": "2m",  # 2026-12-26: a delayed runner on a free machine
    "agent-hub-start-undecided": "0m",  # #4724: the hub names the worst of the last 4 minutes itself
    "agent-hub-start-unmeasured": "0m",  # #5159: the hub names the age of its newest measurement itself
    "agent-hub-access-queue-still": "0m",  # #4724: the hub counts the seconds itself
    "agent-hub-device-operations-waiting": "5m",  # 2026-12-31: operations over 2 minutes without a reported start
    "agent-hub-restarts-unclean": "0m",  # task 01a29f27: the hub counts the 24 hours of its starts itself
    "agent-hub-github-budget-low": "0m",  # ADR-1051: the hub's view across the executors
    # ADR-1914: every wait for a GitHub quota is a defect, one is enough (replaces agent-hub-github-budget-person-held)
    "agent-hub-github-quota-wait": "0m",
    "agent-hub-github-quota-wait-background": "0m",
    "agent-hub-github-app-events-missing": "0m",  # ADR-1051: the App's own word, read hourly
    "agent-hub-github-hook-silent": "0m",  # ADR-1051: the hub counts the 30 minutes itself
    "agent-hub-github-handoff-failed": "0m",  # ADR-1137: one failed hand-off within 15 minutes is enough
    "agent-hub-request-over-budget": "0m",  # ADR-1191 section 7: one request over its maximum is enough
    "agent-hub-statement-over-budget": "0m",  # ADR-1191 section 7: one statement over its maximum is enough
}


def alert_doc(devices: list[str] | None = None) -> dict[str, Any]:
    doc: dict[str, Any] = yaml.safe_load(assets.render_devices(ALERT_TEXT, devices or ["runner-a"]))
    return doc


def rules(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {rule["uid"]: rule for rule in doc["groups"][0]["rules"]}


def spec_metrics() -> set[str]:
    """The metric names of the table of 08 section 3 (`/ _suffix` shorthands expanded)."""
    text = SPEC.read_text(encoding="utf-8")
    section = text[text.index("## 3. Sink A") : text.index("## 4. Sink B")]
    names: set[str] = set()
    for entry in doc_rows.entries(section, "Metric"):  # one entry per metric (ADR-1040)
        if not entry["Metric"].startswith("`agent_runner_"):
            continue
        previous = ""
        for token in re.findall(r"`(_?[a-z_]+)`", entry["Metric"]):
            if not token.startswith(("agent_runner_", "_")):
                continue
            name = token
            if token.startswith("_"):
                parts = previous.split("_")
                name = "_".join(parts[: len(parts) - token.count("_")]) + token
            names.add(name)
            previous = name
    return names


def runner_metrics() -> set[str]:
    """What the runner's renderer writes for a snapshot with every entity, the daily spend and a subscription that
    cannot be measured."""
    lost = [("01930099-0000-7000-8000-0000000000c1", 0.0, Need("token_expired", "human_check"))]
    found = textfile.metrics_of(sample.snapshot(1.0), spend=sample.SPEND, unmeasurable=lost)
    return {metric.name for metric in found}


def asset_queries() -> list[str]:
    queries = assets.alert_queries(alert_doc())
    for uid in assets.DASHBOARD_UIDS:
        queries += assets.dashboard_queries(assets.dashboard(uid))
    return queries


# -- dashboards ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("uid", [*assets.DASHBOARD_UIDS, *assets.HUB_DASHBOARD_UIDS])
def test_dashboard_schema_and_layout(uid: str) -> None:
    data = assets.dashboard(uid)
    jsonschema.validate(data, DASHBOARD_SCHEMA)
    assert data["uid"] == uid
    ids = [panel["id"] for panel in data["panels"]]
    assert len(ids) == len(set(ids))
    for panel in data["panels"]:
        assert panel["gridPos"]["x"] + panel["gridPos"]["w"] <= 24
        refs = [target["refId"] for target in panel["targets"]]
        assert len(refs) == len(set(refs))
    names = [item["name"] for item in data["templating"]["list"]]
    assert names[0] == "server"
    # every query is restricted by every variable of the dashboard (the selection applies to all panels)
    for panel in data["panels"]:
        for target in panel["targets"]:
            for name in names:
                assert f'{name}=~"${name}"' in target["expr"], (uid, panel["title"], name)


def test_dashboards_cover_the_levels_of_section_5() -> None:
    def metrics(uid: str) -> set[str]:
        return set().union(*(assets.metric_names(q) for q in assets.dashboard_queries(assets.dashboard(uid))))

    assert {
        "agent_runner_device_pool_ready",
        "agent_runner_device_vm_memory_budget_bytes", "agent_runner_device_vm_memory_used_bytes",
        "agent_runner_vm_state", "agent_runner_device_outbox_backlog", "agent_runner_device_hub_connected",
        "agent_runner_device_sync_fatal", "agent_runner_device_capacity_low",
        "agent_runner_github_rate_remaining", "agent_runner_github_rate_limit", "agent_runner_github_requests_total",
    } <= metrics("agent-platform-devices")  # fmt: skip
    assert {
        "agent_runner_vm_cpu_ratio", "agent_runner_vm_memory_bytes", "agent_runner_vm_memory_limit_bytes",
        "agent_runner_vm_disk_used_bytes", "agent_runner_vm_network_receive_bytes_total",
        "agent_runner_vm_network_transmit_bytes_total", "agent_runner_vm_uptime_seconds", "agent_runner_vm_sessions",
        "agent_runner_vm_probe_ok",
    } <= metrics("agent-platform-vms")  # fmt: skip
    assert {
        "agent_runner_session_cpu_ratio", "agent_runner_session_memory_bytes",
        "agent_runner_session_memory_limit_bytes", "agent_runner_session_workspace_bytes",
        "agent_runner_session_io_read_bytes_total", "agent_runner_session_io_write_bytes_total",
        "agent_runner_session_oom_kills_total", "agent_runner_session_hook_denies_total",
        "agent_runner_session_sandbox_denials_total", "agent_runner_session_egress_denied_total",
        "agent_runner_session_model_tokens_total",
    } <= metrics("agent-platform-sessions")  # fmt: skip
    vm_var = next(v for v in assets.dashboard("agent-platform-vms")["templating"]["list"] if v["name"] == "vm")
    assert vm_var["query"] == 'label_values(agent_runner_vm_state{server=~"$server"}, vm)'


def test_the_devices_dashboard_shows_free_ram_cpu_and_disk_and_no_number_of_vms() -> None:
    """contracts/changes/VM-SLOTS.md: a device's room is its RAM, CPU and disk."""
    data = assets.dashboard("agent-platform-devices")
    shown = {panel["title"]: " ".join(target["expr"] for target in panel["targets"]) for panel in data["panels"]}
    assert "agent_runner_device_vm_memory_budget_bytes" in shown["Free RAM for VMs"]
    assert "node_cpu_seconds_total" in shown["Idle CPU cores"]
    assert "node_filesystem_avail_bytes" in shown["Free disk"]
    assert "device_vm_slots" not in "".join(asset_queries())


def test_dashboard_files_are_canonical_json() -> None:
    for path in sorted(assets.DASHBOARD_DIR.glob("*.json")):
        text = path.read_text(encoding="utf-8")
        assert text == json.dumps(json.loads(text), indent=2, ensure_ascii=False) + "\n", path.name
    assert sorted(path.stem for path in assets.DASHBOARD_DIR.glob("*.json")) == sorted(
        (*assets.DASHBOARD_UIDS, *assets.HUB_DASHBOARD_UIDS)
    )


def test_the_hub_dashboard_shows_what_broke_its_maximum() -> None:
    """ADR-1191 section 7: the operator's view of the routes and statements over their maximum, on the metrics the hub
    writes, which name the maximum too; the statements of requests apart from those of the other work, which are only
    shown."""
    data = assets.dashboard("agent-platform-hub")
    written = "\n".join(timing.prom_lines(timing.Timings().snapshot()))
    names = set(re.findall(r"^# TYPE (\S+) ", written, re.MULTILINE))
    names |= {f"{name}_{suffix}" for name in names for suffix in ("bucket", "sum", "count")}
    names.add("agent_hub_textfile_timestamp_seconds")  # the variable `server` (agent_hub.storage.textfile)
    for query in assets.dashboard_queries(data):
        assert set(HUB_METRIC_RE.findall(query)) <= names, query
    panels = {panel["title"]: panel for panel in data["panels"]}
    assert all(panel["type"] == "table" for panel in panels.values())

    def exprs(title: str) -> list[str]:
        return [target["expr"] for target in panels[title]["targets"]]

    routes = exprs("Routes over their maximum (alarmed)")
    over = "> max by (method, route, kind) (max_over_time(agent_hub_request_limit_seconds{"
    assert all(over in expr for expr in routes)
    assert any("histogram_quantile(0.5," in expr for expr in routes)
    assert any("histogram_quantile(0.95," in expr for expr in routes)
    owner = '"(GET|HEAD|POST|PUT|DELETE|OTHER) .+"'
    requests = exprs("Statements of requests over their maximum (alarmed)")
    work = exprs("Statements of jobs and other work over the default maximum (shown, not alarmed)")
    assert all(f"owner=~{owner}" in expr and "group_left (sql)" in expr for expr in requests)
    assert all(f"owner!~{owner}" in expr and "group_left (sql)" in expr for expr in work)
    limit = "> max by (owner, statement) (max_over_time(agent_hub_statement_limit_seconds{"
    assert all(limit in expr for expr in (*requests, *work))
    assert len(panels) == 3
    statement_rule = rules(alert_doc())["agent-hub-statement-over-budget"]["data"][0]["model"]["expr"]
    assert f"owner=~{owner}" in statement_rule  # the dashboard and the alarm split the owners the same way


# -- alert rules -----------------------------------------------------------------------------------------------------


def test_alert_file_schema_and_rules_of_section_5() -> None:
    doc = alert_doc()
    jsonschema.validate(doc, ALERT_SCHEMA)
    found = rules(doc)
    assert list(found) == list(assets.RULE_UIDS)
    assert {uid: rule["for"] for uid, rule in found.items()} == SPEC_RULES
    for uid, rule in found.items():
        data = {item["refId"]: item for item in rule["data"]}
        assert rule["condition"] == "C"
        assert data["A"]["datasourceUid"] == "prometheus"
        assert data["A"]["model"]["datasource"] == {"type": "prometheus", "uid": "prometheus"}
        assert data["B"]["model"]["type"] == "reduce"
        assert data["C"]["model"]["type"] == "threshold"
        assert uid in ALERT_TEXT.split("\napiVersion: 1")[0], f"header comment does not explain {uid}"


def test_section_5_lists_and_classifies_every_rule_once() -> None:
    """Every rule of the alert file has its `- Rule:` entry in section 5 and stands in exactly one group of the
    classification of section 1.2 there (device, runner, VM or session, hub); a hub rule may stand in the group
    "every other `agent-hub-*` rule" instead."""
    text = SPEC.read_text(encoding="utf-8")
    section = text[text.index("## 5. Grafana assets") : text.index("Every line of the runner log")]
    listed = re.findall(r"^- Rule: `([^`]+)`", section, re.M)
    assert sorted(listed) == sorted(assets.RULE_UIDS)
    classified = section[section.index("Where each rule counts") : section.index("- Rule:")]
    named = re.findall(r"`(agent-[a-z-]+)`", classified)
    assert len(named) == len(set(named)), "a rule stands in two groups"
    assert set(named) <= set(assets.RULE_UIDS)
    assert "every other `agent-hub-*` rule" in classified
    missing = [uid for uid in assets.RULE_UIDS if uid not in named and not uid.startswith("agent-hub-")]
    assert missing == []


def test_the_self_check_alert_leaves_out_the_planned_restarts_until_their_bound() -> None:
    """The planned restarts (a decision of the hub: `vm_class`, `decisions` of #1966) raise no critical alert until
    `RESTARTS_PER_HOUR` of them came within an hour, so a flapping decision still shows as a loop. The list comes from
    the runner, so a new planned reason cannot be forgotten in the rule."""
    found = rules(alert_doc())
    expr = " ".join(found["agent-runner-self-check-failed"]["data"][0]["model"]["expr"].split())
    planned = "|".join(selfcheck.PLANNED_REASONS)
    assert set(selfcheck.PLANNED_REASONS) <= set(selfcheck.ASKED_REASONS)
    assert {"metrics_stalled", "metrics_stuck"}.isdisjoint(selfcheck.PLANNED_REASONS)
    assert expr == (
        "sum by (server) (increase(agent_runner_device_self_check_failures_total[15m]))"
        f' + sum by (server) (increase(agent_runner_device_self_restarts_total{{reason!~"{planned}"}}[15m]))'
        f' + (clamp_min(sum by (server) (increase(agent_runner_device_self_restarts_total{{reason=~"{planned}"}}[1h]))'
        f" - {selfcheck.RESTARTS_PER_HOUR - 0.5}, 0)"
        f' or 0 * sum by (server) (increase(agent_runner_device_self_restarts_total{{reason!~"{planned}"}}[15m])))'
    )


def test_rule_expressions_follow_the_sketches_of_section_5() -> None:
    found = rules(alert_doc())

    def expr(uid: str) -> str:
        return " ".join(found[uid]["data"][0]["model"]["expr"].split())

    def evaluator(uid: str) -> dict[str, Any]:
        result: dict[str, Any] = found[uid]["data"][2]["model"]["conditions"][0]["evaluator"]
        return result

    assert "count_over_time(agent_runner_textfile_timestamp_seconds" in expr("agent-runner-textfile-absent")
    assert evaluator("agent-runner-textfile-absent") == {"type": "lt", "params": [20]}
    assert expr("agent-runner-textfile-stale").startswith("time() - ")
    assert evaluator("agent-runner-textfile-stale") == {"type": "gt", "params": [120]}
    assert "agent_runner_device_capacity_low" in expr("agent-runner-capacity-low")
    assert evaluator("agent-runner-capacity-low") == {"type": "gt", "params": [0]}
    assert expr("agent-runner-vm-probe-failed") == "max by (server, vm) (agent_runner_vm_probe_ok)"
    assert "increase(agent_runner_session_oom_kills_total[15m])" in expr("agent-runner-session-oom")
    assert "increase(agent_runner_device_outbox_rejected_total[15m])" in expr("agent-runner-outbox-rejected")
    assert evaluator("agent-runner-outbox-rejected") == {"type": "gt", "params": [0]}
    assert expr("agent-runner-outbox-backlog") == "max by (server) (agent_runner_device_outbox_backlog)"
    assert evaluator("agent-runner-outbox-backlog") == {"type": "gt", "params": [50]}
    assert expr("agent-runner-workvm-steps-failing") == (
        "sum by (server) (increase(agent_runner_workvm_step_failures_total[10m]))"
    )
    assert evaluator("agent-runner-workvm-steps-failing") == {"type": "gt", "params": [100]}
    assert evaluator("agent-runner-self-check-failed") == {"type": "gt", "params": [0]}
    assert expr("agent-runner-workvm-unresponsive") == "max by (server) (agent_runner_workvm_unresponsive)"
    assert evaluator("agent-runner-workvm-unresponsive") == {"type": "gt", "params": [0]}
    assert expr("agent-runner-workvm-boundary") == "max by (server) (1 - agent_runner_workvm_boundary_ok)"
    assert evaluator("agent-runner-workvm-boundary") == {"type": "gt", "params": [0]}
    assert expr("agent-runner-workvm-volume") == "max by (server) (1 - agent_runner_workvm_volume_ok)"
    assert evaluator("agent-runner-workvm-volume") == {"type": "gt", "params": [0]}
    assert expr("agent-runner-guest-memory-high") == "sum by (server, vm) (agent_runner_vm_guest_service_memory_bytes)"
    assert evaluator("agent-runner-guest-memory-high") == {"type": "gt", "params": [300000000]}
    assert "[1h:1m] offset 2h" in expr("agent-runner-guest-memory-growing")
    assert evaluator("agent-runner-guest-memory-growing") == {"type": "gt", "params": [100000000]}
    assert evaluator("agent-runner-sync-fatal") == {"type": "gt", "params": [0]}
    assert evaluator("agent-runner-hub-disconnected") == {"type": "lt", "params": [1]}
    assert expr("agent-runner-subscription-unmeasurable") == (
        "max by (server, subscription, cause, blocker) (agent_runner_subscription_unmeasurable_seconds)"
    )
    assert evaluator("agent-runner-subscription-unmeasurable") == {"type": "gt", "params": [1800]}
    # Release 44: requests waiting for the device's admission
    assert expr("agent-runner-admission-wait") == "max by (server, kind) (agent_runner_admission_wait_seconds)"
    assert evaluator("agent-runner-admission-wait") == {"type": "gt", "params": [120]}
    assert expr("agent-runner-vm-memory") == "max by (server, vm, kind) (agent_runner_vm_memory_alarm)"
    assert evaluator("agent-runner-vm-memory") == {"type": "gt", "params": [0]}
    assert expr("agent-runner-vm-disk-low") == "max by (server, vm, wg) (agent_runner_vm_disk_low)"
    assert evaluator("agent-runner-vm-disk-low") == {"type": "gt", "params": [0]}
    assert expr("agent-runner-threads-high") == "max by (server) (agent_runner_process_threads)"
    assert evaluator("agent-runner-threads-high") == {"type": "gt", "params": [threads.ALERT_THREADS]}
    assert expr("agent-runner-memory-high") == "max by (server) (agent_runner_process_memory_bytes)"
    assert evaluator("agent-runner-memory-high") == {"type": "gt", "params": [2 * 1024**3]}
    assert selfcheck.RESTART_MEMORY_BYTES == 2 * 2 * 1024**3  # the restart comes at twice the alert's threshold
    assert expr("agent-runner-loop-stalls") == ("sum by (server) (increase(agent_runner_device_loop_stalls_total[5m]))")
    assert evaluator("agent-runner-loop-stalls") == {"type": "gt", "params": [25]}
    assert expr("agent-runner-github-quota-low") == (
        "min by (server, account, resource) ((agent_runner_github_rate_remaining / agent_runner_github_rate_limit)"
        " and on (server, account, resource) (agent_runner_github_rate_reset_timestamp_seconds > time()))"
    )
    assert evaluator("agent-runner-github-quota-low") == {"type": "lt", "params": [0.2]}
    assert expr("agent-runner-hub-unreachable") == "max by (server, lane) (agent_runner_hub_unreachable_seconds)"
    assert evaluator("agent-runner-hub-unreachable") == {"type": "gt", "params": [600]}


def test_the_rule_of_outdated_vms_and_goldens_fires_for_each_one_kept_too_long() -> None:
    """ADR-093 addendum PR-5895: the runner counts what is older than the hub's bound, so any count is a defect."""
    found = rules(alert_doc())["agent-runner-outdated-held"]["data"]
    expr = " ".join(found[0]["model"]["expr"].split())
    assert expr == "max by (server, kind) (agent_runner_device_outdated_held)"
    assert found[2]["model"]["conditions"][0]["evaluator"] == {"type": "gt", "params": [0]}


def test_the_restart_rule_reads_what_the_hub_writes() -> None:
    """Task 01a29f27: the hub's starts after a process that ended without its orderly stop, as
    `agent_hub.health.restarts` writes them into `agent_hub.prom`; two within 24 hours fire."""
    found = rules(alert_doc())["agent-hub-restarts-unclean"]["data"]
    assert " ".join(found[0]["model"]["expr"].split()) == 'max by (server) (agent_hub_unclean_starts{window="24h"})'
    assert found[2]["model"]["conditions"][0]["evaluator"] == {"type": "gt", "params": [1]}
    now = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
    state = restarts.State(starts=((now, False),), started=True)
    assert 'agent_hub_unclean_starts{window="24h"} 1' in restarts.prom_lines(state, now)


def test_the_standstill_rule_reads_what_the_hub_writes() -> None:
    """ADR-1417: one led pull request that waits without a reason, starts late or whose decision keeps failing is an
    error, by cause; the text of the rule names every cause the hub writes."""
    rule = rules(alert_doc())["agent-hub-coordinator-standstill"]
    found = rule["data"]
    expr = " ".join(found[0]["model"]["expr"].split())
    assert expr == f"max by (server, cause) ({standstill.NAME})"
    assert found[2]["model"]["conditions"][0]["evaluator"] == {"type": "gt", "params": [0]}
    for cause in standstill.CAUSES:
        assert f'{standstill.NAME}{{cause="{cause}"}} 1' in standstill.lines({cause: 1})
        assert f"({cause})" in rule["annotations"]["description"]


def test_the_task_wipe_rule_fires_on_a_failed_wipe_of_the_last_two_hours() -> None:
    """ADR-776: the rule `agent-runner-task-wipe-failed` and its threshold."""
    found = rules(alert_doc())["agent-runner-task-wipe-failed"]["data"]
    assert " ".join(found[0]["model"]["expr"].split()) == (
        "sum by (server) (increase(agent_runner_device_task_wipe_failures_total[2h]))"
    )
    assert found[2]["model"]["conditions"][0]["evaluator"] == {"type": "gt", "params": [0]}


HUB_METRIC_RE = re.compile(r"\bagent_hub_[a-z_]+\b")


def test_the_alarms_of_the_maximum_rule_read_what_the_hub_writes() -> None:
    """ADR-1191 section 7: one alarm per route and one per statement shape and owner, on the metrics
    `agent_hub.http.timing` writes; the maximum is the one the hub writes beside the duration, so no rule holds a number
    of its own and no route is exempt; only the statements of a request alarm; the count each shows (D) is checked by a
    promtool expression test."""
    found = rules(alert_doc())
    written = "\n".join(timing.prom_lines(timing.Timings().snapshot()))
    names = set(re.findall(r"^# TYPE (\S+) ", written, re.MULTILINE))
    names |= {f"{name}_{suffix}" for name in names for suffix in ("bucket", "sum", "count")}
    test_doc = yaml.safe_load((MONITORING / "alerting" / "agent-platform.test.yaml").read_text(encoding="utf-8"))
    cases = [case for test in test_doc["tests"] for case in test.get("promql_expr_test", [])]
    expression_tests = {" ".join(case["expr"].split()) for case in cases}
    owner = re.compile("(GET|HEAD|POST|PUT|DELETE|OTHER) .+")
    for uid, limit in (
        ("agent-hub-request-over-budget", "agent_hub_request_limit_seconds"),
        ("agent-hub-statement-over-budget", "agent_hub_statement_limit_seconds"),
    ):
        data = {item["refId"]: item for item in found[uid]["data"]}
        assert set(data) == {"A", "B", "C", "D", "E"}
        evaluator = data["C"]["model"]["conditions"][0]["evaluator"]
        assert evaluator == {"type": "gt", "params": [0]}
        assert f"(max_over_time({limit}[15m]))" in data["A"]["model"]["expr"]
        for ref in ("A", "D"):
            assert set(HUB_METRIC_RE.findall(data[ref]["model"]["expr"])) <= names, (uid, ref)
        assert agent_rules.shown(found[uid]) in expression_tests, uid
        if uid == "agent-hub-statement-over-budget":
            assert f'owner=~"{owner.pattern}"' in data["A"]["model"]["expr"]

    slow_read = found["agent-hub-pulls-read-slow"]["data"][2]["model"]["conditions"][0]["evaluator"]
    assert slow_read == {"type": "gt", "params": [maximum.DEFAULT_SECONDS]}
    # the owners that are requests match, the other work of the hub does not (ADR-1191 section 3)
    request = timing.Owner("POST", "/v1/tasks")
    assert owner.fullmatch(request.name)
    request.answered = True
    assert owner.fullmatch(request.name)
    assert owner.fullmatch(timing.Owner(timing.OTHER, timing.UNMATCHED).name)
    for kind in timing.OWNER_KINDS:
        assert not owner.fullmatch(timing.Owner("", "storage.textfile", kind).name)
    assert not owner.fullmatch(timing.UNATTRIBUTED)
    assert set(owner.pattern[1:].split(")")[0].split("|")) == {*timing.METHODS, timing.OTHER}


def test_absence_rule_has_its_own_zero_fallback_per_device() -> None:
    assert ALERT_TEXT.count(assets.PLACEHOLDER) == 2
    expr = rules(alert_doc(["runner-a", "runner-b"]))["agent-runner-textfile-absent"]["data"][0]["model"]["expr"]
    assert 'server=~"runner-a|runner-b"' in expr
    assert re.findall(r'label_replace\(vector\(0\), "server", "([^"]+)", "", ""\)', expr) == ["runner-a", "runner-b"]
    assert expr.count("vector(0)") == 2
    assert assets.PLACEHOLDER not in assets.render_devices(ALERT_TEXT, ["runner-a"])


@pytest.mark.parametrize(
    ("devices", "message"),
    [([], "at least one"), (["Runner"], "invalid device"), (["a b"], "invalid device"), (["a", "a"], "duplicate")],
)
def test_device_names_are_checked(devices: list[str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        assets.render_devices(ALERT_TEXT, devices)


def test_promtool_test_file_covers_every_rule() -> None:
    doc = yaml.safe_load((MONITORING / "alerting" / "agent-platform.test.yaml").read_text(encoding="utf-8"))
    assert doc["rule_files"] == ["agent-platform.rules.yaml"]
    cases = [case for test in doc["tests"] for case in test["alert_rule_test"]]
    for uid in assets.RULE_UIDS:
        firing = [case for case in cases if case["alertname"] == uid and case["exp_alerts"]]
        silent = [case for case in cases if case["alertname"] == uid and not case["exp_alerts"]]
        assert firing, f"{uid} never fires in the promtool tests"
        for case in firing:
            assert all(alert["exp_labels"]["component"] == "agent-platform" for alert in case["exp_alerts"])
        if uid != "agent-runner-sync-fatal":
            assert silent, f"{uid} has no healthy case"
    for test in doc["tests"]:
        assert test["interval"] == "15s"
        for series in test["input_series"]:
            assert assets.metric_names(series["series"]) <= runner_metrics()


def test_promtool_cases_check_the_end_of_every_for_window() -> None:
    """promtool lists firing alerts only: a rule with `for` needs a silent evaluation one minute before a firing one
    in the same case, so a shorter or longer `for` (or a wrong threshold) fails the test."""
    doc = yaml.safe_load((MONITORING / "alerting" / "agent-platform.test.yaml").read_text(encoding="utf-8"))
    pairs = set()
    for test in doc["tests"]:
        minutes: dict[str, set[tuple[int, bool]]] = {}
        for case in test["alert_rule_test"]:
            evaluation = (int(case["eval_time"].rstrip("m")), bool(case["exp_alerts"]))
            minutes.setdefault(case["alertname"], set()).add(evaluation)
        for uid, evaluations in minutes.items():
            if any((at + 1, True) in evaluations for at, firing in evaluations if not firing):
                pairs.add(uid)
    # the rules without `for` fire at their first evaluation (no silent minute before)
    without_for = {
        "agent-runner-session-oom",
        "agent-runner-sync-fatal",
        "agent-runner-vm-broken",
        "agent-runner-outdated-held",
        "agent-runner-store-pool-timeouts",
        "agent-runner-vm-start-failed",
        "agent-runner-workvm-steps-failing",
        "agent-runner-self-check-failed",
        "agent-runner-agent-start-timeout",
        "agent-runner-reads-slow",
        "agent-runner-outbox-rejected",
        "agent-runner-workvm-unresponsive",
        "agent-runner-workvm-boundary",
        "agent-runner-github-quota-low",
        "agent-runner-github-identity-foreign",
        "agent-runner-task-wipe-failed",
        "agent-hub-device-start-failing",
        "agent-hub-device-prompts-late",
        "agent-hub-start-undecided",
        "agent-hub-start-unmeasured",
        "agent-hub-access-queue-still",
        "agent-hub-restarts-unclean",
        "agent-hub-github-budget-low",
        "agent-hub-github-quota-wait",
        "agent-hub-github-quota-wait-background",
        "agent-hub-github-app-events-missing",
        "agent-hub-github-hook-silent",
        "agent-hub-github-handoff-failed",
        "agent-hub-request-over-budget",
        "agent-hub-statement-over-budget",
        "agent-hub-pull-facts-late",
    }
    assert pairs == set(assets.RULE_UIDS) - without_for


# -- consistency with RUN-15 -----------------------------------------------------------------------------------------


def test_spec_table_matches_the_runner_renderer() -> None:
    assert spec_metrics() == runner_metrics()


def test_every_metric_used_exists_in_the_metric_table() -> None:
    used = set().union(*(assets.metric_names(query) for query in asset_queries()))
    assert used, "no metric found"
    assert used <= spec_metrics()
    assert used <= runner_metrics()


def test_every_label_used_exists() -> None:
    for query in asset_queries():
        for selector in re.findall(r"\{([^}]*)\}", query):
            for name in re.findall(r"([a-z_]+)\s*=~?", selector):
                assert name in LABELS, (name, query)
        for grouping in re.findall(r"by \(([^)]*)\)", query):
            assert {item.strip() for item in grouping.split(",")} <= LABELS, query


def test_metric_name_extraction() -> None:
    query = 'sum by (vm) (rate(agent_runner_vm_network_receive_bytes_total{vm=~"$vm"}[1m])) / node_load1'
    assert assets.metric_names(query) == {"agent_runner_vm_network_receive_bytes_total"}


# -- documentation assets --------------------------------------------------------------------------------------------


def test_textfile_section_and_tile_use_only_known_placeholders() -> None:
    section = (MONITORING / "textfile-dir.md").read_text(encoding="utf-8")
    tile = (MONITORING / "inventory-tile.toml").read_text(encoding="utf-8")
    assert set(re.findall(r"<[a-z-]+>", section)) == {"<runner-device>", "<textfile-dir>", "<runner-textfile-dir>"}
    assert set(re.findall(r"<[a-z-]+>", tile)) == {"<runner-device>"}
    assert section.startswith("## Agent runner textfile\n")
    assert "ln -sfn <runner-textfile-dir>/agent_runner.prom <textfile-dir>/agent_runner.prom" in section
    assert 'prom_instance = "localhost:9100"' in tile
    assert textfile.FILE_NAME == "agent_runner.prom"


def test_versions_are_the_ones_of_the_existing_stack() -> None:
    pins = dict(
        line.split("=", 1)
        for line in (MONITORING / "test-stack" / "versions.env").read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    )
    assert (pins["PROMETHEUS_VERSION"], pins["NODE_EXPORTER_VERSION"], pins["GRAFANA_VERSION"]) == (
        "3.11.0",
        "1.8.2",
        "12.4.2",
    )
    for name in ("PROMETHEUS", "NODE_EXPORTER", "GRAFANA"):
        assert re.fullmatch(r"[0-9a-f]{64}", pins[f"{name}_SHA256"])
        assert pins[f"{name}_URL"].startswith("https://")
        assert pins[f"{name}_VERSION"] in pins[f"{name}_URL"]


def test_assets_dir_is_the_package_parent() -> None:
    assert Path(assets.ASSETS) == MONITORING
