"""U-RUN-github-light-starts: the device takes the light-check starts a Review 1 record queued for it outside the core
repositories (`agent_runner.github.light_starts`, docs/platform/pull-request-records.md, "Light checks, Ready and the
prompts outside the core repositories"): the open starts read from the hub (none while the hub has the switch off,
then a rest of `OFF_S`), the gate's rules of the CI controller's light checks (a fork, another base, no listed
workflow, a workflow the branch changed), the dispatch of every listed workflow that declares the input `head` with
exactly the inputs it declares, and the end at the hub; a moved head or a failed read at GitHub ends nothing."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import dispatch, dispatch_facts, light_starts
from agent_runner.github.client import GitHubError
from agent_runner.github.light_starts import HubLightStarts, Start
from agent_runner.sync.http import HubRefusal

REPO, NUMBER, HEAD, BRANCH = "example-org/outside", 7, "c" * 40, "feature/light"
IDS = ("0193002d-0000-7000-8000-000000000001", "0193002d-0000-7000-8000-000000000002")
OPERATION = "0193002d-0000-7000-8000-000000000003"
GUARD = {
    "schema": "pr-guard/v1",
    "a38": {"enforce": ["develop"], "exclude": ["main"], "default": "enforce"},
    "lifecycle": {
        "enabled": True,
        "auto_ready": False,
        "required_workflows": [".github/workflows/pr.yml"],
        "ignored_workflows": [],
        "light_workflows": [".github/workflows/pr.yml", ".github/workflows/lint.yml"],
    },
}
WITH_HEAD = (
    "on:\n  workflow_dispatch:\n    inputs:\n      pr:\n        type: string\n      head:\n        type: string\n"
)
WITHOUT_HEAD = "on:\n  workflow_dispatch:\n    inputs:\n      pr:\n        type: string\n"


def start() -> Start:
    return Start(IDS[0], IDS[1], OPERATION, REPO, NUMBER, HEAD)


def pull_of(*, head: str = HEAD, fork: bool = False, base: str = "develop", state: str = "open") -> dict[str, Any]:
    return {
        "state": state,
        "head": {"sha": head, "ref": BRANCH, "repo": {"id": 2 if fork else 1}},
        "base": {"ref": base, "repo": {"id": 1, "default_branch": "main"}},
    }


class GitHub:
    """A client of GitHub that answers the pull request (`pulls`, one per read, the last again) and keeps the
    dispatches."""

    def __init__(self, *pulls: dict[str, Any], refuse: str | None = None) -> None:
        self.pulls = list(pulls)
        self.refuse = refuse
        self.dispatched: list[tuple[str, Any]] = []

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        if method == "GET":
            if self.refuse is not None:
                raise GitHubError(self.refuse)
            found = self.pulls.pop(0) if len(self.pulls) > 1 else self.pulls[0]
            return SimpleNamespace(data=found)
        self.dispatched.append((path, body))
        return SimpleNamespace(data=None)


def files(monkeypatch: pytest.MonkeyPatch, kept: Mapping[str, str], changed: frozenset[str] = frozenset()) -> None:
    """The files of the repository (`read_file`) and the workflows the branch changed (`dispatch._own_change`)."""

    async def read(_client: Any, repo: str, path: str, ref: str | None) -> bytes | None:
        assert repo == REPO
        text = kept.get(path)
        return None if text is None else text.encode()

    async def own(_client: Any, repo: str, default: str, sha: str, workflow: str) -> str:
        assert (repo, default, sha) == (REPO, "main", HEAD)
        return dispatch_facts.CHANGED if workflow in changed else dispatch_facts.SAME

    monkeypatch.setattr(light_starts, "read_file", read)
    monkeypatch.setattr(dispatch, "_own_change", own)


TREE = {
    ".github/pr-guard.json": json.dumps(GUARD),
    ".github/workflows/pr.yml": WITH_HEAD,
    ".github/workflows/lint.yml": WITHOUT_HEAD,
}


def test_every_listed_workflow_with_the_input_head_is_dispatched(monkeypatch: pytest.MonkeyPatch) -> None:
    files(monkeypatch, TREE)
    github = GitHub(pull_of())
    assert asyncio.run(light_starts.take(github, start())) == ("taken", None)  # type: ignore[arg-type]
    assert github.dispatched == [
        (
            f"/repos/{REPO}/actions/workflows/pr.yml/dispatches",
            {"ref": f"refs/heads/{BRANCH}", "inputs": {"pr": str(NUMBER), "head": HEAD}},
        )
    ]


@pytest.mark.parametrize(
    ("pull", "kept", "changed", "reason"),
    [
        (pull_of(fork=True), TREE, frozenset(), "not_dispatchable"),
        (pull_of(base="main"), TREE, frozenset(), "not_dispatchable"),
        (pull_of(), {}, frozenset(), "no_light_workflows"),
        (pull_of(), {".github/pr-guard.json": "{"}, frozenset(), "no_light_workflows"),
        (pull_of(), TREE, frozenset({"lint.yml"}), "workflow_changed"),
    ],
    ids=["fork", "other-base", "no-file", "unfit-file", "changed"],
)
def test_a_start_the_rules_refuse_dispatches_nothing(
    monkeypatch: pytest.MonkeyPatch, pull: dict[str, Any], kept: dict[str, str], changed: frozenset[str], reason: str
) -> None:
    files(monkeypatch, kept, changed)
    github = GitHub(pull)
    assert asyncio.run(light_starts.take(github, start())) == ("refused", reason)  # type: ignore[arg-type]
    assert github.dispatched == []


@pytest.mark.parametrize(
    "pulls",
    [(pull_of(head="d" * 40),), (pull_of(state="closed"),), (pull_of(), pull_of(head="d" * 40))],
    ids=["moved", "closed", "moved-before-the-dispatch"],
)
def test_a_moved_or_closed_pull_request_ends_nothing(
    monkeypatch: pytest.MonkeyPatch, pulls: tuple[dict[str, Any], ...]
) -> None:
    files(monkeypatch, TREE)
    github = GitHub(*pulls)
    assert asyncio.run(light_starts.take(github, start())) is None  # type: ignore[arg-type]
    assert github.dispatched == []


class Hub:
    """The hub's two routes: the open starts (or a refusal) and the ends it was told."""

    def __init__(self, answer: Any = None, refusal: HubRefusal | None = None) -> None:
        self.answer, self.refusal = answer, refusal
        self.asked = 0
        self.ended: list[tuple[str, Any]] = []

    async def request(self, method: str, target: str, body: Any = None) -> Any:
        if method == "GET":
            self.asked += 1
            if self.refusal is not None:
                raise self.refusal
            return self.answer
        self.ended.append((target, body))
        return {"state": "taken" if body["outcome"] == "taken" else "refused"}


def item(**change: Any) -> dict[str, Any]:
    found = {
        "id": IDS[0],
        "task_id": IDS[1],
        "operation_id": OPERATION,
        "repo": REPO,
        "number": NUMBER,
        "head_sha": HEAD,
        "created_at": "2026-12-24T09:00:00.000Z",
    }
    return found | change


def test_the_read_drops_a_start_outside_the_contract_and_rests_while_the_switch_is_off() -> None:
    hub = Hub({"starts": [item(), item(head_sha="nope"), item(number=0)], "cut": False})
    assert asyncio.run(HubLightStarts(hub).open()) == [start()]
    now = [0.0]
    off = Hub(refusal=HubRefusal(404, "not_found"))
    starts = HubLightStarts(off, clock=lambda: now[0])
    assert asyncio.run(starts.open()) == []
    now[0] = light_starts.OFF_S - 1
    assert asyncio.run(starts.open()) == []
    assert off.asked == 1
    now[0] = light_starts.OFF_S + 1
    assert asyncio.run(starts.open()) == []
    assert off.asked == 2


def test_a_pass_takes_each_start_once_and_a_failed_read_ends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    files(monkeypatch, TREE)
    github = GitHub(pull_of())

    @asynccontextmanager
    async def client_for(_context: Any, _operation: Any, repo: str) -> AsyncIterator[GitHub]:
        assert repo == REPO
        yield github

    async def operation_of(operation_id: str) -> Any:
        return SimpleNamespace(id=operation_id) if operation_id == OPERATION else None

    monkeypatch.setattr(light_starts, "client_for", client_for)
    hub = Hub({"starts": [item(), item(id=IDS[1], operation_id=IDS[0])], "cut": False})
    done = asyncio.run(light_starts.pass_once(None, HubLightStarts(hub), operation_of))
    assert done == [(IDS[0], "taken"), (IDS[1], "no_operation")]
    assert hub.ended == [(f"/v1/device/light-starts/{IDS[0]}", {"outcome": "taken", "reason": None})]
    github.refuse = "server_error"
    failing = Hub({"starts": [item()], "cut": False})
    assert asyncio.run(light_starts.pass_once(None, HubLightStarts(failing), operation_of)) == [(IDS[0], "failed")]
    assert failing.ended == []
