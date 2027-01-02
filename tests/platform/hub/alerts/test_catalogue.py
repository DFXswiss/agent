"""U-HUB-alerts, the catalogue (ADR-4754): `agent_hub.alerts.rules.RULES` and the provisioned rule files name the same
rules with the same titles, severities, thresholds and `for`, the contract and the web client know the same rules and
reasons, and every rule either measures something or says why it does not."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from agent_hub.alerts import rules
from agent_hub.alerts.evaluate import STALE_SECONDS
from agent_hub.alerts.jobs import INTERVAL_SECONDS
from agent_hub.alerts.routes import ALERTS_MAX
from tests.platform.hub.alerts.support import ALERTING, cases

REPO = Path(__file__).parents[4]
SECONDS = {"s": 1, "m": 60, "h": 3600}


def provisioned(name: str) -> list[tuple[Any, ...]]:
    document = yaml.safe_load((ALERTING / name).read_text(encoding="utf-8"))
    found = []
    for rule in (rule for group in document["groups"] for rule in group["rules"]):
        [condition] = [item for item in rule["data"] if item["refId"] == rule["condition"]]
        evaluator = condition["model"]["conditions"][0]["evaluator"]
        [threshold] = evaluator["params"]
        wait = int(rule["for"][:-1]) * SECONDS[rule["for"][-1]]
        labels = rule["labels"]
        found.append(
            (rule["uid"], rule["title"], labels["severity"], labels["component"], evaluator["type"], threshold, wait)
        )
    return found


def test_the_catalogue_names_the_rules_of_the_files_with_their_thresholds() -> None:
    catalogue = [
        (rule.id, rule.title, rule.severity, rule.component, rule.operator, rule.threshold, rule.for_seconds)
        for rule in rules.RULES
    ]
    assert catalogue == [*provisioned("agent-platform.yaml"), *provisioned("ci-queue.yaml")]


def test_every_rule_is_measured_or_says_why_not() -> None:
    for rule in rules.RULES:
        assert (rule.measure is None) != (rule.missing is None), rule.id
        assert rule.missing is None or rule.missing in rules.REASONS, rule.id
        # every rule about the hub itself is evaluated: its figures are the hub's own
        assert rule.measure is not None or not rule.id.startswith("agent-hub-"), rule.id
    evaluated = [rule.id for rule in rules.RULES if rule.measure is not None and not rule.id.startswith("agent-hub-")]
    assert evaluated == [
        "agent-runner-hub-disconnected",
        "agent-runner-vm-broken",
        "agent-runner-workvm-stopped",
        "agent-runner-vm-memory",
    ]


def test_every_evaluated_rule_has_a_case_of_the_operators_tests() -> None:
    assert {name for _, name in cases().values()} == {rule.id for rule in rules.RULES if rule.measure is not None}


def test_the_contract_and_the_web_client_know_the_same_rules_and_reasons() -> None:
    contract = json.loads((REPO / "contracts/api/platform-alerts.response.json").read_text(encoding="utf-8"))
    assert contract["properties"]["alerts"]["maxItems"] == ALERTS_MAX
    reasons = [kind["enum"] for kind in contract["$defs"]["alert"]["properties"]["reason"]["anyOf"] if "enum" in kind]
    assert [set(found) for found in reasons] == [set(rules.REASONS)]
    texts = REPO / "web/src/core/i18n/lazy"
    english = json.loads((texts / "platform-alerts.en.json").read_text(encoding="utf-8"))
    german = json.loads((texts / "platform-alerts.de.json").read_text(encoding="utf-8"))
    names = {key.removeprefix("rule."): text for key, text in english.items() if key.startswith("rule.")}
    assert names == {rule.id: rule.title for rule in rules.RULES}
    assert {key.removeprefix("reason.") for key in english if key.startswith("reason.")} == set(rules.REASONS)
    assert set(german) == set(english)


def test_an_evaluation_outlives_one_missed_pass_and_not_two() -> None:
    assert 2 * INTERVAL_SECONDS < STALE_SECONDS < 3 * INTERVAL_SECONDS
