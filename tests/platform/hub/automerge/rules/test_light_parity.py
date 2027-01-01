"""Parity of the hub's light-check rule (`agent_hub.automerge.rules.light`, ADR-1316 P5) with the device's original
(`agent_runner.github.checks_rule`, frozen as `checks_rule_original` since WP-29a removed its last caller), as ADR-1137
section 5 does for `pulls.a38_reviews`: the same trusted files, workflow runs and check runs, the same light checks,
judgement and refusal."""

from __future__ import annotations

import asyncio
import itertools
import random
from typing import Any

import pytest

from agent_hub.automerge.rules import gate, light
from agent_runner.github import merge as device_merge

from . import checks_rule_original as device
from .fake_github import FakeGitHub

CHECK = ".github/workflows/check.yml"
STATIC = ".github/workflows/static.yml"
WEB = ".github/workflows/web.yml"
CONFIGS: list[dict[str, Any]] = [
    {},
    {"lifecycle": "x"},
    {"lifecycle": {"required_workflows": [CHECK], "required_checks": {CHECK: ["check"]}}},
    {
        "lifecycle": {
            "required_workflows": [CHECK],
            "conditional_workflows": [{"workflow": WEB, "base_branches": ["develop"], "labels_any": ["web"]}],
            "required_checks": {CHECK: ["check"], WEB: ["web / lint"]},
        },
        "workflow_approval": {"workflows": [CHECK, STATIC]},
    },
    {"workflow_approval": {"workflows": [STATIC]}},
    {"workflow_approval": "x"},
    {"workflow_approval": {"workflows": None}},
]
FORMS = (("completed", "success"), ("completed", "failure"), ("completed", "skipped"), ("completed", "cancelled"),
         ("in_progress", None))  # fmt: skip
STATES = ("success", "failure", "pending", "error")
NAMES = ("check", "check / unit", "web / lint", "other")


@pytest.mark.parametrize("config", CONFIGS)
def test_the_light_checks_of_a_pull_request_agree(config: dict[str, Any]) -> None:
    for base, labels in itertools.product(("develop", "main"), (frozenset(), frozenset({"web"}))):
        found, expected = light.light_of(config, base, labels), device.light_of(config, base, labels)
        assert (found.required, found.checks, found.ran, found.known()) == (
            expected.required,
            expected.checks,
            expected.ran,
            expected.known(),
        )


def workflow_runs(rng: random.Random) -> list[dict[str, Any]]:
    raw = []
    for ident in range(rng.randint(0, 4)):
        status, conclusion = rng.choice(FORMS)
        raw.append(
            {
                "id": rng.choice((*[ident + 1] * 6, True, None)),
                "path": rng.choice((CHECK, STATIC, WEB)),
                "status": status,
                "conclusion": conclusion,
                "created_at": rng.choice((*["2026-12-15T10:00:00Z", "2026-12-15T11:00:00Z"] * 3, None)),
            }
        )
    return raw


def test_the_judgement_and_the_refusal_agree() -> None:
    """Where GitHub names the ID and the time of each run, both judge alike. Where one is missing, the hub's own rule
    judges each run no order places (`checks.latest`), so it may refuse more than the original and never less."""
    rng, compared = random.Random(5), {True: 0, False: 0}
    for config in CONFIGS:
        for labels in (frozenset(), frozenset({"web"})):
            found_light = light.light_of(config, "develop", labels)
            expected_light = device.light_of(config, "develop", labels)
            for _ in range(120):
                raw = workflow_runs(rng)
                client: Any = FakeGitHub(lists={"/repos/o/r/actions/runs": raw})
                expected_workflows = asyncio.run(device.workflow_runs(client, "o/r", "a" * 40))
                workflows = [light.workflow_run_of(item) for item in raw]
                assert [{key: run[key] for key in run if key != "id"} for run in workflows] == expected_workflows
                runs = [gate.Status(rng.choice(NAMES), rng.choice(STATES), "", None) for _ in range(rng.randint(0, 4))]
                ported = [device_merge.Status(*vars(run).values()) for run in runs]
                bad = light.judge(found_light, workflows, runs)
                judged = device.judge(expected_light, expected_workflows, ported)
                named = all(run["id"] is not None and run["order"][0] for run in workflows)
                compared[named] += 1
                if not named:
                    assert light.code_of(bad) is not None or device.code_of(judged) is None
                    continue
                assert bad == judged
                found_code = light.code_of(bad)
                assert found_code == device.code_of(bad)
                expected = None if found_code is None else device.refusal_text(*found_code)
                if not expected_light.known():
                    expected = None
                assert light.refusal(found_light, workflows, runs) == expected
    assert min(compared.values()) > 100  # both kinds are judged


def test_the_refusal_of_an_unreadable_file_and_its_texts_agree() -> None:
    assert light.refusal(None, [], []) == device.refusal_text("light_unreadable")
    for code in light.CODES:
        for names in ((), ("a",), ("a", "b")):
            assert light.refusal_text(code, names) == device.refusal_text(code, names)
    assert light.CODES == device.CODES
    assert light.WORKFLOW_PAGES == device.WORKFLOW_PAGES
