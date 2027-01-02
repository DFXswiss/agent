"""Test support of the alert rules (ADR-4754): the cases of the operator's rule tests, run through the hub's evaluation.

`deploy/monitoring/alerting/agent-platform.test.yaml` holds for every rule the series that make it fire and those that
do not, with the minutes at which it is looked at. `replay` measures the same series once a minute, as the hub does,
evaluates the rule after each measurement and tells which of its series fire at a minute. A `server` of an `agent_hub_*`
series is a hub of its own; one of an `agent_runner_*` series is a device of one hub.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from agent_hub.alerts import evaluate, rules
from agent_hub.alerts.figures import Figures, Labels, Series, labels_of

ALERTING = Path(__file__).parents[4] / "deploy/monitoring/alerting"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
INTERVAL = 15
_LABEL = re.compile(r'(\w+)="([^"]*)"')
_PART = re.compile(r"(?P<first>_|-?[\d.]+)(?:(?P<step>[+-][\d.]+))?(?:x(?P<times>\d+))?")
DEVICE_SERIES = {
    "agent_runner_device_hub_connected": "connected",
    "agent_runner_device_vms_broken": "set_aside",
    "agent_runner_device_run_remains": "run_remains",
    "agent_runner_vm_memory_alarm": "memory",
}
"""The runner's metrics whose value the hub holds as well, and the input that carries it."""


def rule(name: str) -> rules.Rule:
    [found] = [item for item in rules.RULES if item.id == name]
    return found


def expand(values: str) -> list[float | None]:
    """The samples of promtool's short form: `ax3` is a and three more, `a+bx3` grows by b, `_x3` is three gaps, and
    `stale` is the mark of a series that ended, here a gap as well."""
    found: list[float | None] = []
    for part in values.replace("stale", "_").split():
        parsed = _PART.fullmatch(part)
        assert parsed is not None, part
        times = int(parsed["times"] or 0)
        if parsed["first"] == "_":
            found += [None] * max(times, 1)
        else:
            first, step = float(parsed["first"]), float(parsed["step"] or 0)
            found += [first + step * index for index in range(times + 1)]
    return found


@cache
def rule_tests() -> list[dict[str, Any]]:
    """The tests of the operator's file. Its name does not start with `test`: pytest would collect it where it is
    imported."""
    document = yaml.safe_load((ALERTING / "agent-platform.test.yaml").read_text(encoding="utf-8"))
    return list(document["tests"])


def cases() -> dict[str, tuple[int, str]]:
    """Every case of a rule the hub evaluates: the test and the rule by a readable name."""
    evaluated = {item.id for item in rules.RULES if item.measure is not None}
    return {
        f"{name}-{index}": (index, name)
        for index, test in enumerate(rule_tests())
        for name in sorted({case["alertname"] for case in test["alert_rule_test"]} & evaluated)
    }


class Hub:
    """One hub that evaluates `rule` once a minute from given series, its rows and kept values in memory."""

    def __init__(self, item: rules.Rule) -> None:
        self.item = item
        self.rows: dict[evaluate.Key, evaluate.Row] = {}
        self.past: dict[str, dict[Labels, list[tuple[float, float]]]] = {}

    def measure(self, minute: int, series: Mapping[str, Series], devices: rules.Devices | None = None) -> None:
        """Measure `series` at `minute` and evaluate the rule."""
        now = EPOCH + timedelta(minutes=minute)
        figures = Figures(now.timestamp(), frozenset(series), series)
        for kept in rules.KEPT:
            for labels, value in kept.values(figures).items():
                self.past.setdefault(kept.metric, {}).setdefault(labels, []).append((figures.at, value))
        self.judge(now, rules.Inputs(figures, self.past, devices or rules.Devices()))

    def judge(self, now: datetime, inputs: rules.Inputs) -> list[evaluate.Row]:
        """Evaluate the rule at `now` from `inputs`; the rows, of which the hub keeps those it would load again."""
        rows = evaluate.evaluate([self.item], inputs, self.rows, now)
        self.rows = {row.key: row for row in rows if row.listed or row.labels == evaluate.RULE_ROW}
        return rows

    @property
    def row(self) -> evaluate.Row:
        """The rule's own row."""
        return self.rows[(self.item.id, evaluate.RULE_ROW)]

    def firing(self) -> list[dict[str, str]]:
        """The labels of the series that fire."""
        return [
            {key: value for key, value in json.loads(row.labels).items() if key != "scope"}
            for row in self.rows.values()
            if row.labels != evaluate.RULE_ROW and row.state == "firing"
        ]


def _series(test: Mapping[str, Any]) -> list[tuple[str, dict[str, str], list[float | None]]]:
    found = []
    for item in test["input_series"]:
        name, _, labels = item["series"].partition("{")
        found.append((name, dict(_LABEL.findall(labels)), expand(str(item["values"]))))
    return found


def replay(index: int, item: rules.Rule, minutes: Collection[int]) -> dict[int, list[dict[str, str]]]:
    """The firing series of `item` at each of `minutes` in the test `index`, each with its `server`."""
    test = rule_tests()[index]
    assert test["interval"] == f"{INTERVAL}s"
    series = _series(test)
    of_devices = item.id.startswith("agent-runner-")
    servers = ["hub"] if of_devices else sorted({labels["server"] for _, labels, _ in series})
    hubs = {server: Hub(item) for server in servers}
    found: dict[int, list[dict[str, str]]] = {minute: [] for minute in minutes}
    lost: dict[str, datetime | None] = {}
    for minute in range(max(minutes) + 1):
        at = minute * 60 // INTERVAL
        now = [(name, labels, values[at]) for name, labels, values in series if at < len(values)]
        for server, hub in hubs.items():
            if of_devices:
                found_now = _devices([(n, labels, v) for n, labels, v in now if v is not None], minute, lost)
                lost = dict(found_now.connected)
                hub.measure(minute, {}, found_now)
            else:
                measured: dict[str, dict[Labels, float]] = {}
                for name, labels, value in now:
                    if labels["server"] == server and value is not None:
                        rest = labels_of({key: text for key, text in labels.items() if key != "server"})
                        measured.setdefault(name, {})[rest] = value
                hub.measure(minute, measured)
            if minute in found:
                found[minute] += [{"server": server, **labels} for labels in hub.firing()]
    if of_devices:  # the operator names the device `server`
        for minute, alerts in found.items():
            found[minute] = [{**{k: v for k, v in a.items() if k != "device"}, "server": a["device"]} for a in alerts]
    return found


def _devices(
    now: list[tuple[str, dict[str, str], float]], minute: int, before: Mapping[str, datetime | None]
) -> rules.Devices:
    """The inputs of a minute; a device is lost since the first minute it is, which the minute `before` tells."""
    connected: dict[str, datetime | None] = {}
    set_aside: dict[str, int] = {}
    memory: dict[tuple[str, str, str], bool] = {}
    run_remains: dict[str, int] = {}
    for name, labels, value in now:
        kind, device = DEVICE_SERIES[name], labels["server"]
        if kind == "connected":
            connected[device] = None if value == 1 else before.get(device) or EPOCH + timedelta(minutes=minute)
        elif kind == "set_aside":
            set_aside[device] = int(value)
        elif kind == "run_remains":
            run_remains[device] = int(value)
        else:
            memory[(device, labels["vm"], labels["kind"])] = value == 1
    return rules.Devices(connected, set_aside, memory, run_remains)
