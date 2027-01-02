#!/usr/bin/env python3
"""Regression contract for the agent platform rules (agent-platform.yaml).

Source of the file: DFXswiss/agent deploy/monitoring/ (prepared patch). Pinned here: the nine rules and their
UIDs (at most 40 characters, the Grafana limit), the group conventions (folder Infrastructure, interval 1m,
execErrState and noDataState OK), the labels severity and component, the query/reduce/threshold wiring and the
per-device zero fallback of the absence rule: every device in its selector has its own
label_replace(vector(0), "server", "<device>", "", "") and no other zero exists. A bare `or vector(0)` would
fire forever, and a device in the selector without a fallback would vanish unnoticed.
"""

from pathlib import Path
import re
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[3]
ALERTS = sorted(ROOT.glob("infrastructure/*/monitoring-stack/grafana/provisioning/alerting/agent-platform.yaml"))
DASHBOARDS = sorted(
    ROOT.glob("infrastructure/*/monitoring-stack/grafana/provisioning/dashboards/json/Agent platform/*.json")
)
UIDS = [
    "agent-runner-textfile-absent",
    "agent-runner-textfile-stale",
    "agent-runner-capacity-low",
    "agent-runner-vm-probe-failed",
    "agent-runner-session-oom",
    "agent-runner-sync-fatal",
    "agent-runner-hub-disconnected",
    "agent-hub-database-per-task",
    "agent-hub-pulls-read-slow",
    "agent-hub-pulls-read-failing",
    "agent-hub-pull-facts-late",
    "agent-hub-coordinator-standstill",
    "agent-hub-mirror-projector-late",
    "agent-hub-mirror-reconciliation-late",
    "agent-hub-github-reports-unfolded",
    "agent-hub-mirror-process-gone",
    "agent-hub-database-growth",
    "agent-hub-data-volume-warning",
    "agent-hub-data-volume-critical",
    "agent-hub-github-deliveries-fill-disk",
    "agent-git-mirror-volume-low",
    "agent-hub-github-hook-unhealthy",
    "agent-hub-github-deliveries-lost",
    "agent-hub-github-redelivery-refused",
    "agent-hub-github-redelivery-failing",
    "agent-runner-vm-broken",
    "agent-runner-store-pool-timeouts",
    "agent-runner-vm-start-failed",
    "agent-runner-workvm-steps-failing",
    "agent-runner-self-check-failed",
    "agent-runner-agent-start-timeout",
    "agent-runner-admission-wait",
    "agent-runner-reads-slow",
    "agent-runner-github-identity-foreign",
    "agent-runner-outbox-rejected",
    "agent-runner-outbox-backlog",
    "agent-runner-subscription-unmeasurable",
    "agent-runner-workvm-unresponsive",
    "agent-runner-vm-memory",
    "agent-runner-vm-disk-low",
    "agent-runner-workvm-boundary",
    "agent-runner-workvm-volume",
    "agent-runner-guest-memory-high",
    "agent-runner-guest-memory-growing",
    "agent-runner-threads-high",
    "agent-runner-memory-high",
    "agent-runner-loop-stalls",
    "agent-runner-github-quota-low",
    "agent-runner-task-wipe-failed",
    "agent-runner-hub-unreachable",
    "agent-hub-device-start-failing",
    "agent-hub-device-prompts-late",
    "agent-hub-start-undecided",
    "agent-hub-start-unmeasured",
    "agent-hub-access-queue-still",
    "agent-hub-device-operations-waiting",
    "agent-hub-restarts-unclean",
    "agent-hub-github-budget-low",
    "agent-hub-github-quota-wait",
    "agent-hub-github-quota-wait-background",
    "agent-hub-github-app-events-missing",
    "agent-hub-github-hook-silent",
    "agent-hub-github-handoff-failed",
    "agent-hub-request-over-budget",
    "agent-hub-statement-over-budget",
]


class AgentPlatformAlerts(unittest.TestCase):
    def setUp(self):
        self.assertEqual(len(ALERTS), 1, "agent-platform.yaml not found exactly once")
        self.doc = yaml.safe_load(ALERTS[0].read_text())
        self.rules = {rule["uid"]: rule for rule in self.doc["groups"][0]["rules"]}

    def test_group(self):
        self.assertEqual(self.doc["apiVersion"], 1)
        self.assertEqual(len(self.doc["groups"]), 1)
        group = self.doc["groups"][0]
        self.assertEqual((group["folder"], group["interval"]), ("Infrastructure", "1m"))

    def test_rules(self):
        self.assertEqual(list(self.rules), UIDS)
        for uid, rule in self.rules.items():
            self.assertLessEqual(len(uid), 40)
            self.assertEqual((rule["execErrState"], rule["noDataState"]), ("OK", "OK"), uid)
            self.assertEqual(rule["labels"]["component"], "agent-platform", uid)
            self.assertIn(rule["labels"]["severity"], {"warning", "critical"}, uid)
            data = {item["refId"]: item for item in rule["data"]}
            self.assertEqual(rule["condition"], "C", uid)
            self.assertEqual(data["A"]["datasourceUid"], "prometheus", uid)
            self.assertEqual((data["B"]["model"]["reducer"], data["B"]["model"]["expression"]), ("last", "A"), uid)
            self.assertEqual(data["C"]["model"]["expression"], "B", uid)
            # a second figure the rule shows: D on Prometheus, E its last value; no condition reads it
            self.assertIn(set(data), ({"A", "B", "C"}, {"A", "B", "C", "D", "E"}), uid)
            if "D" in data:
                self.assertEqual(data["D"]["datasourceUid"], "prometheus", uid)
                self.assertEqual((data["E"]["model"]["reducer"], data["E"]["model"]["expression"]), ("last", "D"), uid)

    def test_absence_has_one_zero_fallback_per_device(self):
        expr = {item["refId"]: item for item in self.rules[UIDS[0]]["data"]}["A"]["model"]["expr"]
        devices = re.search(r'server=~"([^"]+)"', expr).group(1).split("|")
        fallbacks = re.findall(r'label_replace\(vector\(0\), "server", "([^"]+)", "", ""\)', expr)
        self.assertEqual(fallbacks, devices)
        self.assertNotIn("<runner-device>", expr)
        self.assertEqual(expr.count("vector(0)"), len(devices))

    def test_dashboards(self):
        uids = sorted(yaml.safe_load(path.read_text())["uid"] for path in DASHBOARDS)
        self.assertEqual(
            uids, ["agent-platform-devices", "agent-platform-hub", "agent-platform-sessions", "agent-platform-vms"]
        )


if __name__ == "__main__":
    unittest.main()
