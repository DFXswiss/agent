"""Parity of the hub's loader of the trusted `.github/pr-guard.json` (`agent_hub.automerge.rules.guard_config`,
ADR-1316 P5 piece 1) with the guard's own (`agent_cli.pr_guard_config`) and with the device's read of it
(`agent_runner.github.automerge.trusted_config`), as ADR-1137 section 5 does for `pulls.a38_reviews`: the same text
gives the same normalized object or the same refusal, and the helpers give the same answers for the same objects. The
inputs reach every branch of the copy."""

from __future__ import annotations

import asyncio
import base64
import copy
import json
from typing import Any

import pytest

from agent_cli import pr_guard_config as original
from agent_hub.automerge.rules import guard_config as hub
from agent_hub.pulls.github_app import GitHubAppError
from agent_runner.github.client import GitHubError
from tests.platform.hub.automerge.rules import device_original as device

WORKFLOW = ".github/workflows/platform-pr-check.yml"
STATIC = ".github/workflows/platform-static.yml"
IGNORED = ".github/workflows/ci-cancel.yml"
CONDITIONAL = ".github/workflows/release.yaml"

BASE: dict[str, Any] = {
    "schema": "pr-guard/v1",
    "a38": {"enforce": ["develop"], "exclude": ["staging"], "default": "exclude"},
    "workflow_approval": {"enabled": True, "workflows": [WORKFLOW, STATIC]},
    "held_run_drain": {"enabled": False},
    "environment_approval": {"enabled": True, "environment": "ci", "workflows": [WORKFLOW]},
    "lifecycle": {
        "enabled": True,
        "auto_ready": True,
        "required_workflows": [WORKFLOW],
        "ignored_workflows": [IGNORED],
        "conditional_workflows": [{"workflow": CONDITIONAL, "base_branches": ["main"], "labels_any": ["ci"]}],
        "required_checks": {WORKFLOW: ["check"], CONDITIONAL: ["release"]},
    },
    "one_review_authors": ["Some-One", "other"],
    "company_accounts": ["dfx-agent[bot]", "Company"],
    "public_ci_on_github": True,
    "auto_merge": {"bases": ["develop"], "protected_paths": [".github/**", "src/agent_cli/a38_guard.py"]},
}


def _set(path: tuple[Any, ...], value: Any) -> dict[str, Any]:
    """`BASE` with the value at `path` replaced (`...` as value: the key removed)."""
    found = copy.deepcopy(BASE)
    target: Any = found
    for step in path[:-1]:
        target = target[step]
    if value is ...:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return found


MUTATIONS: list[tuple[tuple[Any, ...], Any]] = [
    (("schema",), "pr-guard/v2"),
    (("schema",), 1),
    (("schema",), ...),
    (("extra",), 1),
    (("a38",), []),
    (("a38", "default"), "maybe"),
    (("a38", "default"), 1),
    (("a38", "default"), ...),
    (("a38", "extra"), 1),
    (("a38", "enforce"), "develop"),
    (("a38", "enforce"), ["x"] * 257),
    (("a38", "enforce"), [""]),
    (("a38", "enforce"), [7]),
    (("a38", "enforce"), ["-bad"]),
    (("a38", "enforce"), ["a..b"]),
    (("a38", "enforce"), ["a//b"]),
    (("a38", "enforce"), ["a/"]),
    (("a38", "enforce"), ["a."]),
    (("a38", "enforce"), ["a.lock"]),
    (("a38", "enforce"), ["a{b}"]),
    (("a38", "enforce"), ["develop", "develop"]),
    (("a38", "enforce"), ["staging"]),
    (("a38", "exclude"), ["develop", "main"]),
    (("workflow_approval",), []),
    (("workflow_approval", "extra"), 1),
    (("workflow_approval", "enabled"), 1),
    (("workflow_approval", "workflows"), "x"),
    (("workflow_approval", "workflows"), [WORKFLOW] * 65),
    (("workflow_approval", "workflows"), ["ci.yml"]),
    (("workflow_approval", "workflows"), [7]),
    (("workflow_approval", "workflows"), [".github/workflows/" + "a" * 250 + ".yml"]),
    (("workflow_approval", "workflows"), [WORKFLOW, WORKFLOW]),
    (("workflow_approval", "workflows"), []),
    (("workflow_approval",), {"enabled": False, "workflows": []}),
    (("workflow_approval",), ...),
    (("held_run_drain",), "x"),
    (("held_run_drain", "extra"), 1),
    (("held_run_drain", "enabled"), "yes"),
    (("held_run_drain",), ...),
    (("environment_approval",), 1),
    (("environment_approval", "environment"), ...),
    (("environment_approval", "enabled"), None),
    (("environment_approval", "environment"), ""),
    (("environment_approval", "environment"), "e" * 256),
    (("environment_approval", "environment"), 5),
    (("environment_approval", "workflows"), {}),
    (("environment_approval", "workflows"), [WORKFLOW] * 65),
    (("environment_approval", "workflows"), ["x.yml"]),
    (("environment_approval", "workflows"), [WORKFLOW, WORKFLOW]),
    (("environment_approval", "workflows"), []),
    (("environment_approval",), {"enabled": False, "environment": "ci", "workflows": []}),
    (("environment_approval",), ...),
    (("lifecycle",), "x"),
    (("lifecycle", "extra"), 1),
    (("lifecycle", "enabled"), ...),
    (("lifecycle", "enabled"), 1),
    (("lifecycle", "auto_ready"), "x"),
    (("lifecycle", "required_workflows"), "x"),
    (("lifecycle", "required_workflows"), [WORKFLOW] * 65),
    (("lifecycle", "required_workflows"), [{}]),
    (("lifecycle", "required_workflows"), [WORKFLOW, WORKFLOW]),
    (("lifecycle", "ignored_workflows"), ["bad"]),
    (("lifecycle", "ignored_workflows"), [WORKFLOW]),
    (("lifecycle", "conditional_workflows"), "x"),
    (("lifecycle", "conditional_workflows"), [{}] * 65),
    (("lifecycle", "conditional_workflows"), ["x"]),
    (("lifecycle", "conditional_workflows"), [{"workflow": CONDITIONAL}]),
    (("lifecycle", "conditional_workflows"), [{"workflow": ["x"], "base_branches": [], "labels_any": ["a"]}]),
    (("lifecycle", "conditional_workflows"), [{"workflow": WORKFLOW, "base_branches": [], "labels_any": ["a"]}]),
    (("lifecycle", "conditional_workflows"), [{"workflow": CONDITIONAL, "base_branches": "x", "labels_any": []}]),
    (("lifecycle", "conditional_workflows"), [{"workflow": CONDITIONAL, "base_branches": [], "labels_any": []}]),
    (("lifecycle", "conditional_workflows"), [{"workflow": CONDITIONAL, "base_branches": [], "labels_any": "a"}]),
    (("lifecycle", "conditional_workflows"), [{"workflow": CONDITIONAL, "base_branches": [], "labels_any": [""]}]),
    (("lifecycle", "conditional_workflows"), [{"workflow": CONDITIONAL, "base_branches": [], "labels_any": [3]}]),
    (("lifecycle", "conditional_workflows"), [{"workflow": CONDITIONAL, "base_branches": [], "labels_any": ["a\n"]}]),
    (
        ("lifecycle", "conditional_workflows"),
        [{"workflow": CONDITIONAL, "base_branches": [], "labels_any": ["l" * 101]}],
    ),
    (
        ("lifecycle", "conditional_workflows"),
        [{"workflow": CONDITIONAL, "base_branches": [], "labels_any": ["a"] * 65}],
    ),
    (
        ("lifecycle", "conditional_workflows"),
        [{"workflow": CONDITIONAL, "base_branches": [], "labels_any": ["a", "a"]}],
    ),
    (("lifecycle", "conditional_workflows"), [{"workflow": CONDITIONAL, "base_branches": [], "labels_any": ["a"]}]),
    (("lifecycle", "conditional_workflows"), ...),
    (("lifecycle", "required_checks"), ...),
    (("lifecycle", "required_checks"), []),
    (("lifecycle", "required_checks"), {STATIC: ["x"]}),
    (("lifecycle", "required_checks"), {WORKFLOW: "check"}),
    (("lifecycle", "required_checks"), {WORKFLOW: []}),
    (("lifecycle", "required_checks"), {WORKFLOW: ["x"] * 65}),
    (("lifecycle", "required_checks"), {WORKFLOW: [""]}),
    (("lifecycle", "required_checks"), {WORKFLOW: [1]}),
    (("lifecycle", "required_checks"), {WORKFLOW: ["c" * 256]}),
    (("lifecycle", "required_checks"), {WORKFLOW: ["a", "a"]}),
    (("lifecycle", "light_workflows"), [WORKFLOW, STATIC]),
    (("lifecycle", "light_workflows"), [WORKFLOW]),
    (("lifecycle", "light_workflows"), []),
    (("lifecycle", "light_workflows"), "x"),
    (("lifecycle", "light_workflows"), ["pr.yml"]),
    (("lifecycle", "light_workflows"), [WORKFLOW, WORKFLOW]),
    (("lifecycle", "light_workflows"), [f".github/workflows/w{index}.yml" for index in range(17)]),
    (("lifecycle", "light_workflows"), [IGNORED]),
    (("lifecycle", "enabled"), False),
    (("lifecycle", "required_workflows"), []),
    (("workflow_approval", "enabled"), False),
    (("lifecycle", "auto_ready"), False),
    (("lifecycle",), ...),
    (("one_review_authors",), "x"),
    (("one_review_authors",), ["a"] * 65),
    (("one_review_authors",), ["-a"]),
    (("one_review_authors",), [5]),
    (("one_review_authors",), ["bot[bot]"]),
    (("one_review_authors",), ["Ab", "aB"]),
    (("one_review_authors",), ...),
    (("company_accounts",), ["a" * 40]),
    (("company_accounts",), ["x[bot]", "X[bot]"]),
    (("company_accounts",), ...),
    (("public_ci_on_github",), "yes"),
    (("public_ci_on_github",), False),
    (("public_ci_on_github",), ...),
    (("auto_merge",), []),
    (("auto_merge", "extra"), 1),
    (("auto_merge", "bases"), "develop"),
    (("auto_merge", "bases"), ...),
    (("auto_merge", "protected_paths"), "x"),
    (("auto_merge", "protected_paths"), ["p"] * 65),
    (("auto_merge", "protected_paths"), ["é"]),
    (("auto_merge", "protected_paths"), [""]),
    (("auto_merge", "protected_paths"), [3]),
    (("auto_merge", "protected_paths"), ["a", "a"]),
    (("auto_merge", "protected_paths"), ...),
    (("auto_merge",), ...),
]

RAW_TEXTS = [
    "",
    "[]",
    "not json",
    '{"schema": "pr-guard/v1", "schema": "pr-guard/v1"}',
    '{"schema": NaN}',
    '{"schema": Infinity}',
    '{"schema": 1e999}',
    '{"schema": 1.5}',
    "[" * 100000 + "]" * 100000,
    '{"a": "\\ud800"}',
]


def texts() -> list[str]:
    return [json.dumps(BASE)] + [json.dumps(_set(path, value)) for path, value in MUTATIONS] + RAW_TEXTS


def outcome(module: Any, text: str) -> tuple[str, Any]:
    try:
        return "ok", module.load_pr_guard_config(text)
    except ValueError as error:
        return "refused", str(error)


@pytest.mark.parametrize("text", texts())
def test_the_loaders_agree(text: str) -> None:
    assert outcome(hub, text) == outcome(original, text)


def test_the_mutations_reach_both_outcomes() -> None:
    found = {outcome(hub, text)[0] for text in texts()}
    assert found == {"ok", "refused"}


CONFIGS: list[Any] = [
    None,
    {},
    "x",
    outcome(hub, json.dumps(BASE))[1],
    {"one_review_authors": "x", "company_accounts": "x"},
    {"one_review_authors": ["Some-One", 3], "company_accounts": ["A", 3]},
    {"public_ci_on_github": True, "lifecycle": "x"},
    {"public_ci_on_github": True, "lifecycle": {"enabled": False, "required_workflows": [WORKFLOW]}},
    {"public_ci_on_github": True, "lifecycle": {"enabled": True, "required_workflows": []}},
    {"a38": "x"},
    {"a38": {"enforce": "x", "exclude": [], "default": "enforce"}},
    {"a38": {"enforce": [], "exclude": [], "default": "maybe"}},
    {"a38": {"enforce": ["develop"], "exclude": ["staging"], "default": "enforce"}},
]
LOGINS = ["some-one", "OTHER", "nobody", "", 5]
BRANCHES = [
    ("develop", ""),
    ("staging", ""),
    ("feature/x", ""),
    ("main", ""),
    ("main", "main"),
    ("bad..name", ""),
    ("", ""),
]


def answer(call: Any) -> tuple[str, Any]:
    try:
        return "ok", call()
    except ValueError as error:
        return "refused", str(error)
    except AttributeError as error:  # a config that is no object at all: both fail the same way
        return "broken", str(error)


@pytest.mark.parametrize("config", CONFIGS)
def test_the_helpers_agree(config: Any) -> None:
    for login in LOGINS:
        assert hub.one_review_for(config, login) == original.one_review_for(config, login)  # type: ignore[arg-type]
    assert hub.company_accounts(config) == original.company_accounts(config)
    assert hub.public_ci_on_github(config) == original.public_ci_on_github(config)
    for base_ref, default_branch in BRANCHES:
        assert answer(lambda: hub.evaluate_a38_scope(config, base_ref, default_branch)) == answer(  # noqa: B023
            lambda: original.evaluate_a38_scope(config, base_ref, default_branch)  # noqa: B023
        )


class Read:
    """The backbone's read of a file: its text, None for a missing file, or a failure."""

    def __init__(self, found: str | Exception | None) -> None:
        self.found = found
        self.asked: list[tuple[str, str, str]] = []

    async def get(self, path: str, params: Any = None) -> Any:
        raise AssertionError("not read")

    async def items(self, path: str, **_: Any) -> list[Any]:
        raise AssertionError("not read")

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        self.asked.append((repo, path, ref))
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


class Answer:
    def __init__(self, data: Any) -> None:
        self.data = data


class Client:
    """The device's client of the same file: `GET .../contents/.github/pr-guard.json?ref=`."""

    def __init__(self, found: str | None) -> None:
        self.found = found

    async def request(self, method: str, path: str, params: Any = None) -> Answer:
        assert (method, path, params) == ("GET", "/repos/o/r/contents/.github/pr-guard.json", {"ref": "develop"})
        if self.found is None:
            raise GitHubError("not_found", status=404)
        return Answer({"content": base64.b64encode(self.found.encode("utf-8")).decode("ascii")})


@pytest.mark.parametrize("found", [None, json.dumps(BASE), json.dumps(_set(("schema",), "x")), "not json"])
def test_trusted_reads_as_the_device_did(found: str | None) -> None:
    read = Read(found)

    async def both() -> tuple[tuple[str, Any], tuple[str, Any]]:
        try:
            mine: tuple[str, Any] = ("ok", await hub.trusted(read, "o/r", "develop"))
        except ValueError:
            mine = ("refused", None)
        try:
            theirs: tuple[str, Any] = ("ok", await device.trusted_config(Client(found), "o/r", "develop"))  # type: ignore[arg-type]
        except device.Unread:
            theirs = ("refused", None)
        return mine, theirs

    mine, theirs = asyncio.run(both())
    assert mine == theirs
    assert read.asked == [("o/r", ".github/pr-guard.json", "develop")]


@pytest.mark.parametrize("code", ["rate_limited", "throttled", "forbidden", "invalid_answer"])
def test_trusted_raises_a_failed_read(code: str) -> None:
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(hub.trusted(Read(GitHubAppError(code)), "o/r", "develop"))
    assert raised.value.code == code
