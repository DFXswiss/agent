"""Parity of the hub's approval policy (`agent_hub.automerge.rules.policy`, ADR-1316 P5 piece 2) with the device's
(`agent_runner.github.approval_policy`, `automerge.guard_of`, `automerge.own_verdicts`, `automerge.release_rule_bases`,
`review_rule.central_model`), as ADR-1137 section 5 does for `pulls.a38_reviews`.

The hub's `SHIPPED` is pinned to the runner's `approval-policy.json` without its feature switches, so a change of the
policy outside the switches fails here until the hub's copy follows, while a switch stays a one-line change
(CONTRIBUTING.md). This test never reads the shipped switches (`test_feature_switch_pins.py`): it drops their key
before it compares, and every policy it hands the device carries switches of its own."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
from typing import Any

import pytest

from agent_hub.automerge.rules import checks
from agent_hub.automerge.rules import policy as hub
from agent_hub.automerge.rules.read import HOLDING
from agent_hub.pulls.github_app import GitHubAppError
from agent_runner.github import approval_gate, review2_decision, review_rule
from agent_runner.github import approval_policy as original
from agent_runner.github.client import GitHubError
from tests.platform.hub.automerge.rules import device_original as device

OWN_SWITCHES = {"dev": False, "stg": False, "prd": False}
"""Switches of the test's own, handed to the device's parser, which requires them; never the shipped ones."""


def shipped_without_switches() -> dict[str, Any]:
    data = json.loads(original.PATH.read_text(encoding="utf-8"))
    return {key: value for key, value in data.items() if key != hub.SWITCHES}


def with_switches(data: Any) -> Any:
    return {**data, hub.SWITCHES: OWN_SWITCHES} if isinstance(data, dict) else data


def test_the_hub_copy_is_the_runner_file_without_its_switches() -> None:
    assert shipped_without_switches() == hub.SHIPPED, (
        "the approval policy changed: copy src/agent_runner/github/approval-policy.json without `environments` into "
        "agent_hub.automerge.rules.policy.SHIPPED"
    )


def _set(path: tuple[Any, ...], value: Any) -> dict[str, Any]:
    found = copy.deepcopy(dict(hub.SHIPPED))
    target: Any = found
    for step in path[:-1]:
        target = target[step]
    if value is ...:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return found


MUTATIONS: list[tuple[tuple[Any, ...], Any]] = [
    (("schema",), "approval-policy/v2"),
    (("schema",), ...),
    (("extra",), 1),
    (("check_name",), 3),
    (("check_name",), "bad!"),
    (("check_name",), "agent/{base}"),
    (("check_app_id",), True),
    (("check_app_id",), 0),
    (("check_app_id",), "1"),
    (("repositories",), "DFXswiss/*"),
    (("repositories",), ["x/y"] * 65),
    (("repositories",), ["bad"]),
    (("repositories",), [3]),
    (("repositories",), ["a/b", "a/b"]),
    (("repositories",), []),
    (("a38",), []),
    (("a38", "extra"), 1),
    (("a38", "inline"), ...),
    (("a38", "inline"), []),
    (("a38", "guard_removed"), []),
    (("a38", "accounts"), []),
    (("a38", "accounts"), ["bad login!"]),
    (("a38", "attribution"), {"org_variable": "covered", "verified_digest": "a" * 64}),
    (("a38", "attribution"), None),
    (("a38", "attribution"), {}),
    (("a38", "attribution"), {"org_variable": "covered"}),
    (("a38", "attribution"), {"org_variable": "absent", "verified_digest": "a" * 64}),
    (("a38", "attribution"), {"org_variable": "covered", "verified_digest": "A" * 64}),
    (("a38", "attribution"), {"org_variable": "covered", "verified_digest": "a" * 63}),
    (("a38", "attribution"), {"org_variable": "covered", "verified_digest": 5}),
    (("a38", "attribution"), {"org_variable": "covered", "verified_digest": "a" * 64, "extra": 1}),
    (("bases",), []),
    (("bases",), {}),
    (("bases",), {f"b{n}": {"heads": "feature", "reviews": "a38", "merge": "agent"} for n in range(65)}),
    (("bases", "bad name"), {"heads": "feature", "reviews": "a38", "merge": "agent"}),
    (("bases", "develop"), "x"),
    (("bases", "develop", "extra"), 1),
    (("bases", "develop", "merge"), ...),
    (("bases", "develop", "heads"), "other"),
    (("bases", "develop", "heads"), []),
    (("bases", "develop", "heads"), ["a b"]),
    (("bases", "develop", "reviews"), "some"),
    (("bases", "develop", "merge"), "robot"),
    (("bases", "develop", "review2_model"), 5),
    (("bases", "develop", "review2_model"), "Bad Model"),
    (("bases", "develop", "review2_model"), ...),
    (("bases", "staging", "review2_model"), "model-1"),
    (("bases", "main", "heads"), ["staging", "develop"]),
    (("bases", "develop", "review2_model_preferred"), ...),
    (("bases", "develop", "review2_model_preferred"), 5),
    (("bases", "develop", "review2_model_preferred"), {"model": "gpt-6.3-astra"}),
    (("bases", "develop", "review2_model_preferred"), {"model": "Bad", "program": "codex-app-server"}),
    (("bases", "develop", "review2_model_preferred"), {"model": "m-1", "program": "antigravity-cli"}),
    (("bases", "develop", "review2_model_preferred"), {"model": "claude-fable-5-2", "program": "codex-app-server"}),
    (("bases", "develop", "review2_model_preferred", "extra"), 1),
    (("bases", "staging", "review2_model_preferred"), {"model": "m-1", "program": "codex-app-server"}),
    (("required_checks",), "x"),
    (("required_checks",), ["bad!"]),
    (("required_checks",), []),
    (("release_held_runs",), 1),
    (("release_held_runs", "enabled"), "no"),
    (("release_held_runs", "never"), ["bad"]),
    (("release_held_runs", "never"), [".github/workflows/a.yml"]),
    (("release_held_runs", "enabled"), True),
    (("review2_waiver",), {}),
    (("review2_waiver", "prefix"), 3),
    (("review2_waiver", "prefix"), " padded"),
    (("review2_waiver", "prefix"), ""),
    (("review2_waiver", "prefix"), "p" * 101),
    (("review2_waiver", "prefix"), "Without Review 2:"),
    (("review2_waiver", "accounts"), "x"),
    (("review2_waiver", "accounts"), [1] * 65),
    (("review2_waiver", "accounts"), [0]),
    (("review2_waiver", "accounts"), [True]),
    (("review2_waiver", "accounts"), [5, 5]),
    (("review2_waiver", "accounts"), [5, 6]),
]
POLICIES: list[Any] = [dict(hub.SHIPPED), [], "x", None] + [_set(path, value) for path, value in MUTATIONS]


def fields(found: Any) -> tuple[Any, ...]:
    return (
        found.check_name,
        found.repositories,
        dataclasses.asdict(found.rule),
        found.a38_inline,
        found.a38_guard_removed,
        found.a38_accounts,
        found.check_app_id,
        found.a38_org_covered,
    )


def outcome(parse: Any, data: Any) -> tuple[str, Any]:
    try:
        return "ok", fields(parse(data))
    except ValueError as error:
        return "refused", str(error)


@pytest.mark.parametrize("data", POLICIES)
def test_the_parsers_agree(data: Any) -> None:
    assert outcome(hub.parse, data) == outcome(original.parse, with_switches(data))


def test_the_mutations_reach_both_outcomes() -> None:
    assert {outcome(hub.parse, data)[0] for data in POLICIES} == {"ok", "refused"}


def test_the_copy_refuses_the_switches() -> None:
    """The hub's policy has no switches: a policy that carries them is out of its form."""
    with pytest.raises(hub.PolicyInvalid, match="unknown keys: environments"):
        hub.parse(with_switches(dict(hub.SHIPPED)))


def device_policy(data: Any) -> original.Policy:
    return original.parse(with_switches(data))


REPOS = ("DFXswiss/agent", "dfxswiss/AGENT", "DFXswiss/other", "Other/agent", "21gifts/app", "21gifts/other")
BASES = ("develop", "staging", "main", "feature/x")


@pytest.mark.parametrize("data", [dict(hub.SHIPPED)] + [p for p in POLICIES if outcome(hub.parse, p)[0] == "ok"])
def test_the_readings_of_the_rule_agree(data: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    mine, theirs = hub.load(data), device_policy(data)
    monkeypatch.setattr(original, "load", lambda path=None: theirs)
    # the device takes the hub's decision of a base with a preferred Review 2 model from its device state (ADR-1882)
    monkeypatch.setattr(review2_decision, "_HELD", [mine.decisions()])
    assert mine.release_rule_bases() == device.release_rule_bases()
    for repo in REPOS:
        assert mine.guard_removed(repo) == theirs.a38_for(repo)[1]
        assert mine.a38_for(repo) == theirs.a38_for(repo)
        assert mine.serves(repo) == theirs.serves(repo)
        for base in BASES:
            assert mine.review2_model(repo, base) == review_rule.central_model(repo, base)
    for base in BASES:
        assert as_dict(mine.rule.base(base)) == as_dict(theirs.rule.base(base))


def as_dict(found: Any) -> dict[str, Any] | None:
    return None if found is None else dataclasses.asdict(found)


def test_the_shipped_policy_loads_and_a_broken_one_refuses() -> None:
    assert hub.load().check_name == hub.SHIPPED["check_name"]
    with pytest.raises(ValueError, match="schema"):
        hub.load({**hub.SHIPPED, "schema": "x"})


@pytest.mark.parametrize("repo", ["21gifts/app", "21gifts/api"])
def test_the_repositories_of_the_second_organization_have_the_rules_of_the_first(repo: str) -> None:
    """ADR-871, addendum of 2026-12-26: the same Review 2 model and the same source of the verdict into `develop`,
    and never a merge of the hub into `main`; another repository of that account is not served."""
    policy = hub.load()
    assert policy.serves(repo)
    assert policy.guard_removed(repo)
    assert policy.review2_model(repo, "develop") == policy.review2_model("DFXswiss/agent", "develop") is not None
    main = policy.rule.base("main")
    assert main is not None
    assert main.merge == "human"
    assert not policy.serves("21gifts/other")


def test_without_a_policy_the_readings_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(path: Any = None) -> original.Policy:
        raise original.PolicyInvalid("broken")

    monkeypatch.setattr(original, "load", broken)
    monkeypatch.setattr(hub, "SHIPPED", {"schema": "broken"})
    assert hub.own_verdicts("develop") == device.own_verdicts("develop") == frozenset({"A38 / report (develop)"})
    assert device.release_rule_bases() is None  # the hub's backbone gets `ValueError` from `load` instead
    with pytest.raises(hub.PolicyInvalid):
        hub.load()
    assert review_rule.central_model("DFXswiss/agent", "develop") is None
    assert asyncio.run(hub.guard_of(Read([], []), "DFXswiss/agent", "a" * 40, "develop")) == ("failure", "status")
    assert asyncio.run(device.guard_of(Client([], []), "DFXswiss/agent", "a" * 40, "develop")) == ("failure", "status")  # type: ignore[arg-type]


def test_own_verdicts_agree(monkeypatch: pytest.MonkeyPatch) -> None:
    theirs = device_policy(dict(hub.SHIPPED))
    monkeypatch.setattr(original, "load", lambda path=None: theirs)
    for base in BASES:
        assert hub.own_verdicts(base) == device.own_verdicts(base)


# -- guard_of --------------------------------------------------------------------------------------------------------

APP = hub.SHIPPED["check_app_id"]


def run(
    ident: Any, *, name: str = "agent/approval", app: Any = APP, status: str = "completed", conclusion: Any = None
) -> Any:
    return {"id": ident, "name": name, "app": {"id": app}, "status": status, "conclusion": conclusion}


RUN_LISTS: list[list[Any]] = [
    [],
    ["not an object"],
    [run(1, conclusion="success")],
    [run(1, conclusion="failure")],
    [run(1, status="in_progress")],
    [run(1, app=99, conclusion="success")],
    [run(1, app="x", conclusion="success")],
    [{"id": 1, "name": "agent/approval", "app": "x", "status": "completed", "conclusion": "success"}],
    [run(1, name="other", conclusion="success")],
    [run("1", conclusion="success")],
    [run(1, conclusion="failure"), run(2, conclusion="success")],
    [run(2, conclusion="success"), run(1, conclusion="failure")],
    [run(3, conclusion="neutral"), run(2, conclusion="success")],
]


def status(context: str, state: Any, login: Any) -> Any:
    return {"context": context, "state": state, "creator": {"login": login} if login is not None else None}


GUARD = "A38 / report (develop)"
STATUS_LISTS: list[list[Any]] = [
    [],
    ["not an object"],
    [status(GUARD, "success", "github-actions[bot]")],
    [status(GUARD, "pending", "dfxswiss-pr-guard[bot]")],
    [status(GUARD, "failure", "github-actions[bot]")],
    [status(GUARD, "error", "github-actions[bot]")],
    [status(GUARD, "success", "someone")],
    [status(GUARD, "success", None)],
    [{"context": GUARD, "state": "success", "creator": {"login": 5}}],
    [status("other", "success", "github-actions[bot]")],
    [status(GUARD, "failure", "github-actions[bot]"), status(GUARD, "success", "github-actions[bot]")],
    [status(GUARD, "success", "someone"), status(GUARD, "pending", "github-actions[bot]")],
]


class Read:
    """The backbone's read: the check runs and statuses of the head, or a failure of `GitHubAppError`."""

    def __init__(self, runs: list[Any] | Exception, statuses: list[Any] | Exception) -> None:
        self.runs, self.statuses = runs, statuses
        self.asked: list[tuple[str, Any, Any, int]] = []

    async def get(self, path: str, params: Any = None) -> Any:
        raise AssertionError("not read")

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        raise AssertionError("not read")

    async def items(self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10) -> list[Any]:
        self.asked.append((path, key, params, max_pages))
        found = self.runs if path.endswith("/check-runs") else self.statuses
        if isinstance(found, Exception):
            raise found
        return found


class Client:
    """The device's client of the same answers (`GitHubClient.items`), with failures of `GitHubError`."""

    def __init__(self, runs: list[Any] | Exception, statuses: list[Any] | Exception) -> None:
        self.runs, self.statuses = runs, statuses
        self.asked: list[tuple[str, Any, Any, int]] = []

    async def items(self, path: str, *, key: str | None = None, max_pages: int = 100, query: Any = None) -> list[Any]:
        self.asked.append((path, key, query, max_pages))
        found = self.runs if path.endswith("/check-runs") else self.statuses
        if isinstance(found, Exception):
            raise found
        return found


HEAD = "b" * 40


def both(repo: str, runs: Any, statuses: Any, mine_error: Any = None, their_error: Any = None) -> tuple[Any, Any]:
    read = Read(mine_error if mine_error is not None else runs, mine_error if mine_error is not None else statuses)
    client = Client(
        their_error if their_error is not None else runs, their_error if their_error is not None else statuses
    )
    mine = asyncio.run(hub.guard_of(read, repo, HEAD, "develop"))
    theirs = asyncio.run(device.guard_of(client, repo, HEAD, "develop"))  # type: ignore[arg-type]
    assert read.asked == client.asked
    return mine, theirs


@pytest.fixture
def shipped_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """The device reads the same policy as the hub's `SHIPPED`, with switches of the test's own."""
    theirs = device_policy(dict(hub.SHIPPED))
    monkeypatch.setattr(original, "load", lambda path=None: theirs)


@pytest.mark.usefixtures("shipped_policy")
@pytest.mark.parametrize("runs", RUN_LISTS)
def test_the_gate_verdict_agrees(runs: list[Any]) -> None:
    mine, theirs = both("DFXswiss/agent", runs, [])
    assert mine == theirs
    assert mine[1] == "approval"


def judged(**changes: Any) -> Any:
    """The gate's check run for a head of `DFXswiss/agent` whose facts are `changes`, with the text the gate writes."""
    told: dict[str, Any] = {"head_ref": "feature", "base_ref": "develop", "mergeable": True, "checks": "success"}
    found = approval_gate.Facts("DFXswiss/agent", 1, True, False, HEAD, **{**told, **changes})
    title, text = approval_gate.summary(approval_gate.evaluate(device_policy(dict(hub.SHIPPED)).rule, found), HEAD)
    return {**run(2, conclusion="failure"), "output": {"title": title, "summary": text}}


REFUSALS: list[tuple[dict[str, Any], bool]] = [
    ({"shared": True}, True),
    ({"mergeable": False}, True),
    ({"ci_changed": True}, True),
    ({"base_ref": "nowhere"}, True),
    ({"base_ref": "main"}, True),
    ({"base_ref": "main", "same_repo": False}, True),
    ({"shared": True, "checks": "pending"}, True),
    # what the checks, the reviews or a failed read explain is no reason of its own
    ({"checks": "pending"}, False),
    ({"checks": "none"}, False),
    ({"checks": "failure"}, False),
    ({"checks": "failure", "failing": (approval_gate.SHARED,)}, False),
    ({"truncated": True}, False),
    ({"missing": ("lint",)}, False),
    ({"mergeable": None}, False),
    ({"ci_changed": None}, False),
    ({"a38_reasons": (approval_gate.SECOND_REVIEW_MISSING,)}, False),
    ({"review_reasons": (approval_gate.RECORDS_UNREAD,)}, False),
]


@pytest.mark.parametrize(("changes", "own"), REFUSALS)
def test_a_reason_of_the_gates_own_is_known_by_its_words(changes: dict[str, Any], *, own: bool) -> None:
    """The words the gate writes, in its own code: a changed sentence there fails here."""
    verdict = judged(**changes)
    proven: set[str] = set()
    read = Read([verdict, run(1, conclusion="success")], [])
    found = asyncio.run(hub.guard_of(read, "DFXswiss/agent", HEAD, "develop", proven=proven))
    assert found == ("failure", "approval")
    assert proven == ({hub.REFUSED} if own else set())


@pytest.mark.parametrize("output", [None, {}, {"summary": None}, "text"])
def test_a_verdict_without_a_text_says_nothing_of_its_reason(output: Any) -> None:
    """As the hub's mirror of the check runs answers it."""
    assert hub.refuses_itself({**judged(shared=True), "output": output}) is False
    assert hub.refuses_itself({**judged(shared=True), "conclusion": "success"}) is False


@pytest.mark.usefixtures("shipped_policy")
@pytest.mark.parametrize("statuses", STATUS_LISTS)
def test_the_guard_status_agrees(statuses: list[Any]) -> None:
    mine, theirs = both("DFXswiss/other", [], statuses)
    assert mine == theirs
    assert mine[1] == "status"


@pytest.mark.usefixtures("shipped_policy")
@pytest.mark.parametrize("repo", ["DFXswiss/agent", "DFXswiss/other"])
@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("not_found", "not_found"),
        ("forbidden", "forbidden"),
        ("invalid_answer", "invalid_response"),
        ("unavailable", "server_error"),
        ("unreachable", "unreachable"),
    ],
)
def test_a_failed_read_is_a_failure_as_on_the_device(repo: str, code: str, kind: str) -> None:
    """The App client's code and the device client's kind of the same failure (`pulls.github_app`, `GitHubError`)."""
    mine, theirs = both(repo, [], [], GitHubAppError(code), GitHubError(kind))
    assert mine == theirs
    assert mine[0] == "failure"
    proven: set[str] = set()
    lost = Read(GitHubAppError(code), GitHubAppError(code))
    assert asyncio.run(hub.guard_of(lost, repo, HEAD, "develop", proven=proven)) == mine
    assert proven == {checks.GUARD_UNREAD}


def test_a_verdict_whose_newest_run_is_not_known_did_not_read() -> None:
    proven: set[str] = set()
    read = Read([run("1", conclusion="failure"), run(1, conclusion="success")], [])
    found = asyncio.run(hub.guard_of(read, "DFXswiss/agent", HEAD, "develop", proven=proven))
    assert (found, proven) == (("failure", "approval"), {checks.GUARD_UNREAD})


@pytest.mark.usefixtures("shipped_policy")
@pytest.mark.parametrize("repo", ["DFXswiss/agent", "DFXswiss/other"])
@pytest.mark.parametrize("code", sorted(HOLDING))
def test_a_holding_failure_is_raised(repo: str, code: str) -> None:
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(hub.guard_of(Read(GitHubAppError(code), GitHubAppError(code)), repo, HEAD, "develop"))
    assert raised.value.code == code
