"""U-RUN-github ADR-1035: the reads of the repository overview on the central executor - the hub's class rule applied
to GitHub's facts, the reads a webhook event asks for, the assignment, the full read with the end of the pull requests
GitHub no longer lists, the reads of single pull requests and of the facts, the reports and every failure.

GitHub and the hub are doubles of this module (their answers in the form the real ones give); the device's workgroup
keys come from a stand-in of the key store."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto import context as link_crypto
from agent_runner.crypto import repos as crypto
from agent_runner.github import client as github_client
from agent_runner.github import events, identity, ops, overview, quota
from agent_runner.github.client import GitHubError
from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import store_scope_key
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..reconcile.rig import Rig

WK = bytes(range(32))
ORG = "11111111-1111-7111-8111-111111111111"
WG = "22222222-2222-7222-8222-222222222222"
WATCH = "33333333-3333-7333-8333-333333333333"
ADMIN = "44444444-4444-7444-8444-444444444444"
REPO = "Example-Org/Example"
KEYS = crypto.keys(WK)


def sealed_name(repo: str = REPO) -> str:
    return crypto.seal_watch(KEYS["watch"], org=ORG, wg=WG, epoch=1, watch_id=WATCH, repo=repo)


def entry_item(**changes: Any) -> dict[str, Any]:
    item = {
        "watch_id": WATCH,
        "org_id": ORG,
        "wg_id": WG,
        "epoch": 1,
        "sealed": sealed_name(),
        "added_by": ADMIN,
        "open": [],
    }
    item.update(changes)
    return item


def node(number: int, **changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "number": number,
        "title": f"Change {number}",
        "isDraft": False,
        "state": "OPEN",
        "author": {"login": "someone"},
        "headRefName": f"feature/{number}",
        "baseRefName": "develop",
        "headRefOid": f"{number:040x}",
        "mergeable": "MERGEABLE",
        "reviewDecision": "APPROVED",
        "updatedAt": "2026-12-12T12:00:00Z",
        "labels": {"nodes": []},
        "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}]},
    }
    found.update(changes)
    return found


def branch(state: str | None) -> dict[str, Any]:
    return {"target": {"statusCheckRollup": None if state is None else {"state": state}}}


FACTS = {
    "isPrivate": False,
    "defaultBranchRef": {"name": "main"},
    "issues": {"totalCount": 4},
    "develop": branch("SUCCESS"),
    "staging": None,
    "main": branch(None),
}


class Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines.append(text)

    def flush(self) -> None:
        return None


@dataclass
class Hub:
    answers: dict[tuple[str, str], Any] = field(default_factory=dict)
    sent: list[tuple[str, str, Any]] = field(default_factory=list)

    async def request(self, method: str, target: str, body: Any = None) -> Any:
        self.sent.append((method, target, body))
        found = self.answers.get((method, target), {})
        if isinstance(found, Exception):
            raise found
        return found


@dataclass
class GitHub:
    pages: list[list[dict[str, Any]]] = field(default_factory=lambda: [[node(1)]])
    pulls: dict[int, dict[str, Any]] = field(default_factory=dict)
    facts: dict[str, Any] = field(default_factory=lambda: dict(FACTS))
    error: GitHubError | None = None
    asked: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    kinds: list[tuple[str, str | None]] = field(default_factory=list)
    """The type of work of each query (`quota.CALLER`): the overview's reads are background work (ADR-1051)."""
    errors: list[dict[str, Any]] = field(default_factory=list)

    async def graphql_read(
        self, query: str, variables: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        self.kinds.append(quota.CALLER.get())
        return await self._answer(query, variables), list(self.errors)

    async def _answer(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        name = query.split("(", maxsplit=1)[0].rsplit(maxsplit=1)[-1]
        self.asked.append((name, dict(variables)))
        if self.error is not None:
            raise self.error
        if name == "RepoOverview":
            index = 0 if variables["after"] is None else int(variables["after"])
            more = index + 1 < len(self.pages)
            page = {
                "pageInfo": {"hasNextPage": more, "endCursor": str(index + 1) if more else None},
                "nodes": self.pages[index],
            }
            return {"repository": {**self.facts, "pullRequests": page}}
        if name == "RepoPulls":
            found = {key: self.pulls.get(value) for key, value in variables.items() if key.startswith("n")}
            return {"repository": {**self.facts, **{f"p{key[1:]}": value for key, value in found.items()}}}
        return {"repository": dict(self.facts)}


@dataclass
class World:
    context: Any
    hub: Hub
    github: GitHub
    held: dict[int, bytes]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    hub, github = Hub(), GitHub()
    held = {1: WK}
    context = SimpleNamespace(log=Log(), stopping=asyncio.Event(), pool=None)
    setattr(context, overview.ATTRIBUTE, overview.State())
    live = SimpleNamespace(is_live=lambda _repo, _now: False)
    settings = SimpleNamespace(cache=live, wall=lambda: 1000.0)
    monkeypatch.setattr(overview, "runtime", lambda _context: SimpleNamespace(client=hub, storage_key=b"s" * 32))
    monkeypatch.setattr(github_client, "settings_for", lambda _context: settings)

    async def key(_context: Any, _storage: bytes, wg: str, epoch: int) -> bytes | None:
        return held.get(epoch) if wg == WG else None

    async def epochs(_context: Any, _wg: str) -> list[int]:
        return sorted(held)

    async def resolve(_request: Any) -> Any:
        return SimpleNamespace(data=lambda: {"github_identity": "x"})

    @contextlib.asynccontextmanager
    async def identity_client(_context: Any, _operation: Any, _data: Any) -> AsyncIterator[GitHub]:
        yield github

    monkeypatch.setattr(overview, "_key", key)
    monkeypatch.setattr(overview, "_epochs", epochs)
    monkeypatch.setattr(identity, "resolve", resolve)
    monkeypatch.setattr(ops, "identity_client", identity_client)
    hub.answers[("GET", overview.TARGET)] = {
        "entries": [entry_item()],
        "refresh_s": 60,
        "live_refresh_s": 300,
        "min_interval_s": 5,
        "unknown_retry_s": [5, 15, 30, 60],
    }
    return World(context, hub, github, held)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def reports(world: World) -> list[Any]:
    return [body for method, target, body in world.hub.sent if method == "POST"]


# -- the class rule --------------------------------------------------------------------------------------------------


DEVELOP = overview.Facts(False, "main", 0, {"develop": "success", "staging": None, "main": None})
NO_DEVELOP = overview.Facts(False, "main", 0, {"develop": None, "staging": None, "main": "none"})


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"headRefName": "develop", "baseRefName": "staging"}, "release"),
        ({"headRefName": "staging", "baseRefName": "main", "isDraft": True}, "release"),
        ({"labels": {"nodes": [{"name": "Superseded"}]}}, "superseded"),
        ({"title": "[superseded by #3] old"}, "superseded"),
        ({"isDraft": True}, "draft"),
        ({"mergeable": "CONFLICTING"}, "conflict"),
        ({"commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "ERROR"}}}]}}, "red"),
        ({"commits": {"nodes": []}}, "ready"),
        ({"reviewDecision": "CHANGES_REQUESTED"}, "waiting"),
        ({"mergeable": "UNKNOWN"}, "waiting"),
        ({"commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "PENDING"}}}]}}, "waiting"),
    ],
)
def test_the_class_of_a_pull_request(changes: dict[str, Any], expected: str) -> None:
    assert overview.classify(node(1, **changes), DEVELOP)["class"] == expected


def test_the_counted_pull_requests_and_the_states() -> None:
    found = overview.classify(node(1), DEVELOP)
    assert found == {
        "state": "open",
        "class": "ready",
        "draft": False,
        "release": False,
        "counted": True,
        "ci": "success",
        "mergeable": "clean",
        "review": "approved",
    }
    assert overview.classify(node(1, baseRefName="main"), DEVELOP)["counted"] is False
    assert overview.classify(node(1, baseRefName="main"), NO_DEVELOP)["counted"] is True
    assert overview.classify(node(1, headRefName="develop", baseRefName="main"), NO_DEVELOP)["counted"] is False
    ended = overview.classify(node(1, state="MERGED", reviewDecision=None, mergeable="UNKNOWN"), DEVELOP)
    assert (ended["state"], ended["review"], ended["mergeable"]) == ("merged", "none", "unknown")
    assert overview.classify({"number": 2}, DEVELOP)["ci"] == "none"


def test_the_end_time_of_an_ended_pull_request() -> None:
    """GitHub's `mergedAt` of a merged and `closedAt` of a closed pull request, in the protocol's time form; nothing for
    an open one, a missing time or one out of form."""
    merged = node(1, state="MERGED", mergedAt="2026-12-12T12:00:00Z", closedAt="2026-12-12T12:00:00Z")
    assert overview.ended_of(merged) == {"ended_at": "2026-12-12T12:00:00.000Z"}
    closed = node(1, state="CLOSED", mergedAt=None, closedAt="2026-12-12T14:00:00.500+02:00")
    assert overview.ended_of(closed) == {"ended_at": "2026-12-12T12:00:00.500Z"}
    assert overview.ended_of(node(1, closedAt="2026-12-12T12:00:00Z")) == {}
    assert overview.ended_of(node(1, state="MERGED")) == {}
    assert overview.ended_of(node(1, state="CLOSED", closedAt="yesterday")) == {}


def test_the_facts_of_a_repository() -> None:
    facts = overview.facts_of(FACTS)
    assert facts == overview.Facts(False, "main", 4, {"develop": "success", "staging": None, "main": "none"})
    assert facts.has_develop
    assert facts.snapshot()["open_issues"] == 4
    assert overview.facts_of({"issues": {"totalCount": 0}}).default == ""
    for bad in ({}, {"issues": {"totalCount": -1}}, {"issues": {"totalCount": True}}):
        with pytest.raises(GitHubError):
            overview.facts_of(bad)


# -- events and hints ------------------------------------------------------------------------------------------------


def test_an_event_schedules_what_it_asks_for(world: World) -> None:
    run(overview.assignment(world.context, b"s", overview.state_for(world.context), 0.0))
    state = overview.state_for(world.context)
    state.heads[WATCH] = {"a" * 40: 7}
    overview.wake(world.context, {"event": "push", "repo": REPO.lower()})
    overview.wake(world.context, {"event": "pull_request", "repo": REPO, "number": 3})
    overview.wake(world.context, {"event": "status", "repo": REPO, "head_sha": "A" * 40})
    overview.wake(world.context, {"event": "check_suite", "repo": REPO, "head_sha": "b" * 40})
    assert state.facts_due == {WATCH}
    assert state.pulls_due == {WATCH: {3: 0.0, 7: 0.0}}
    assert state.wake.is_set()
    state.wake.clear()
    state.facts_due.clear()
    overview.wake(world.context, {"event": "pull_request", "repo": "other/repo", "number": 1})
    overview.wake(world.context, {"event": "pull_request", "repo": REPO})
    overview.wake(world.context, {"event": "pull_request", "number": 1})
    assert not state.wake.is_set()
    assert not state.facts_due
    run(overview.hint(world.context, {}))
    assert state.hinted
    assert state.wake.is_set()


def timed(state: overview.State) -> overview.State:
    state.refresh_s, state.live_refresh_s, state.min_interval_s = 60.0, 300.0, 5.0
    return state


def test_the_pause_follows_the_hub(world: World) -> None:
    state = overview.State()
    # before the hub's first assignment there is no time of the device's own: it waits for the hub's hint
    assert overview.pause(state, 0.0) is None
    with pytest.raises(RuntimeError, match="decision_missing"):
        overview._timing(state)
    timed(state)
    assert overview.pause(state, 0.0) == 60.0
    state.entries[WATCH] = None  # type: ignore[assignment]
    assert overview.pause(state, 0.0) == 5.0


def test_the_pause_wakes_for_the_next_due_read(world: World) -> None:
    """A single read due sooner than the usual pause shortens it (a re-read of an unknown merge state after the hub's
    delay); one held by `min_interval_s` wakes when that has passed; one already due, or of an entry no longer
    assigned, keeps the usual pause, so a round that cannot read never turns into a loop without a pause."""
    state = timed(overview.state_for(world.context))
    state.min_interval_s = 30.0
    state.entries[WATCH] = None  # type: ignore[assignment]
    assert overview.pause(state, 100.0) == 30.0
    state.pulls_due[WATCH] = {1: 105.0, 2: 0.0}
    state.read_at[(WATCH, 2)] = 90.0
    assert overview.pause(state, 100.0) == 5.0
    state.pulls_due[WATCH] = {2: 0.0}
    assert overview.pause(state, 100.0) == 20.0  # 90 + 30
    state.pulls_due[WATCH] = {1: 99.0}
    assert overview.pause(state, 100.0) == 30.0
    state.pulls_due = {ORG: {1: 101.0}}
    assert overview.pause(state, 100.0) == 30.0


# -- the assignment --------------------------------------------------------------------------------------------------


def test_the_assignment_opens_the_entries_and_takes_the_timing(world: World) -> None:
    world.hub.answers[("GET", overview.TARGET)] = {
        "entries": [entry_item(), entry_item(watch_id=ORG), entry_item(epoch=9), "x", entry_item(sealed=5)],
        "refresh_s": 30,
        "live_refresh_s": 120,
        "min_interval_s": 2,
        "unknown_retry_s": [3, 9],
    }
    state = overview.state_for(world.context)
    assert run(overview.assignment(world.context, b"s", state, 5.0)) is True
    assert list(state.entries) == [WATCH]
    assert state.entries[WATCH].repo == REPO
    assert (state.refresh_s, state.live_refresh_s, state.min_interval_s) == (30.0, 120.0, 2.0)
    assert state.unknown_retry_s == (3.0, 9.0)
    assert sum("entry_unopened" in line for line in world.context.log.lines) == 4
    # an entry this device cannot open is reported with its error, so the page shows why it is not read
    assert [(target, body["error"]) for method, target, body in world.hub.sent if method == "POST"] == [
        (f"{overview.TARGET}/{ORG}", "keys_missing"),
        (f"{overview.TARGET}/{WATCH}", "keys_missing"),
        (f"{overview.TARGET}/{WATCH}", "keys_missing"),
    ]
    # an answer without the hub's timing, or with one out of form, is refused: the device keeps no time of its own
    bads: list[dict[str, Any]] = [
        {"live_refresh_s": True},
        {"min_interval_s": 0},
        {"refresh_s": None},
        # the delays of the re-reads of an unknown merge state are the hub's decision as well
        {"unknown_retry_s": None},
        {"unknown_retry_s": []},
        {"unknown_retry_s": 5},
        {"unknown_retry_s": [5, 0]},
        {"unknown_retry_s": [True]},
        {"unknown_retry_s": [1.5]},
    ]
    for bad in bads:
        world.hub.answers[("GET", overview.TARGET)] = {
            "entries": [entry_item()],
            "refresh_s": 40,
            "live_refresh_s": 140,
            "min_interval_s": 4,
            "unknown_retry_s": [7],
            **bad,
        }
        assert run(overview.assignment(world.context, b"s", state, 6.0)) is False
    # nothing of a refused answer is taken, also not the timing that was in form
    assert (state.refresh_s, state.live_refresh_s, state.min_interval_s) == (30.0, 120.0, 2.0)
    assert state.unknown_retry_s == (3.0, 9.0)
    assert sum("decision_missing" in line for line in world.context.log.lines) == len(bads)
    assert sum("decision_missing field=unknown_retry_s" in line for line in world.context.log.lines) == 6
    # every entry of a refused answer is reported with the error, so the page and the CLI show why it is not read
    refused = [body["error"] for method, target, body in world.hub.sent[4:] if method == "POST"]
    assert refused == ["decision_missing"] * len(bads)
    assert {target for method, target, _ in world.hub.sent[4:] if method == "POST"} == {f"{overview.TARGET}/{WATCH}"}
    # an answer without the timing whose entries name no watch reports nothing
    world.hub.sent.clear()
    world.hub.answers[("GET", overview.TARGET)] = {"entries": ["x", {"watch_id": 5}]}
    assert run(overview.assignment(world.context, b"s", state, 6.0)) is False
    assert reports(world) == []
    world.hub.answers[("GET", overview.TARGET)] = {"entries": None}
    assert run(overview.assignment(world.context, b"s", state, 6.0)) is False
    world.hub.answers[("GET", overview.TARGET)] = HubRefusal(404, "not_found") if True else None
    assert run(overview.assignment(world.context, b"s", state, 7.0)) is False


def test_a_failed_first_assignment_is_asked_again(world: World) -> None:
    """A failed read of the assignment is retried on the protocol's backoff or after the hub's `Retry-After`, never
    left until the next hint (a connection that stays up gets none)."""
    state = overview.state_for(world.context)
    state.backoff = Backoff(random=lambda: 0.5)
    good = world.hub.answers[("GET", overview.TARGET)]
    world.hub.answers[("GET", overview.TARGET)] = HubTransportError("down")
    assert run(overview.assignment(world.context, b"s", state, 0.0)) is False
    assert overview.pause(state, 0.0) == 1.0
    assert run(overview.assignment(world.context, b"s", state, 1.0)) is False
    assert overview.pause(state, 1.0) == 2.0
    world.hub.answers[("GET", overview.TARGET)] = HubRefusal(503, "unavailable", None, 17)
    assert run(overview.assignment(world.context, b"s", state, 3.0)) is False
    assert overview.pause(state, 3.0) == 17.0
    # a refusal is the hub's answer (a device of an organization: `403`): no retry, the next hint decides
    world.hub.answers[("GET", overview.TARGET)] = HubRefusal(403, "forbidden")
    assert run(overview.assignment(world.context, b"s", state, 4.0)) is False
    assert overview.pause(state, 4.0) is None
    world.hub.answers[("GET", overview.TARGET)] = good
    assert run(overview.assignment(world.context, b"s", state, 20.0)) is True
    assert (state.retry_s, state.backoff.failures) == (None, 0)
    assert overview.pause(state, 20.0) == 5.0


def test_without_a_hub_nothing_runs(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview, "runtime", lambda _context: None)
    state = overview.state_for(world.context)
    assert run(overview.assignment(world.context, b"s", state, 0.0)) is False
    assert run(overview.report(world.context, WATCH, {})) is False
    world.context.stopping.set()
    run(overview.run(world.context))


# -- the reads -------------------------------------------------------------------------------------------------------


def open_item(number: int) -> dict[str, Any]:
    body = overview.body_of(node(number), REPO)
    tag, sealed, _fp = crypto.seal_pull(KEYS, watch_id=WATCH, epoch=1, body=body)
    return {"tag": tag, "epoch": 1, "sealed": sealed}


def test_a_full_read_reports_every_pull_request_and_the_ended_ones(world: World) -> None:
    world.held[2] = bytes(32)
    world.github.pages = [[node(1), node(2, isDraft=True)], [node(3, headRefName="develop", baseRefName="staging")]]
    world.github.pulls = {9: node(9, state="MERGED")}
    unopened = {"tag": "x" * 43, "epoch": 1, "sealed": "y"}
    world.hub.answers[("GET", overview.TARGET)]["entries"] = [
        entry_item(open=[open_item(1), open_item(9), unopened, {"tag": "z" * 43, "epoch": 7, "sealed": "q"}])
    ]
    run(overview.round_once(world.context, b"s", 100.0))
    (body,) = reports(world)
    assert body["snapshot"] == {
        "private": False,
        "open_issues": 4,
        "branches": {"develop": "success", "staging": None, "main": "none"},
    }
    pulls = {item["tag"]: item for item in body["pulls"]}
    assert len(pulls) == 4
    merged = pulls[crypto.tag(KEYS["tag"], REPO, 9)]
    assert (merged["state"], merged["epoch"]) == ("merged", 1)  # the entry's epoch, also after a rotation
    release = pulls[crypto.tag(KEYS["tag"], REPO, 3)]
    assert (release["class"], release["counted"]) == ("release", False)
    one = pulls[crypto.tag(KEYS["tag"], REPO, 1)]
    assert one["links"] == [
        {"epoch": 1, "tag": link_crypto.pr_link_tag(link_crypto.pr_link_key(WK), REPO, 1)},
        {"epoch": 2, "tag": link_crypto.pr_link_tag(link_crypto.pr_link_key(bytes(32)), REPO, 1)},
    ]
    opened = crypto.open_pull(KEYS, watch_id=WATCH, epoch=1, pull_tag=one["tag"], sealed=one["sealed"])
    assert opened["title"] == "Change 1"
    assert [name for name, _ in world.github.asked] == ["RepoOverview", "RepoOverview", "RepoPulls"]
    state = overview.state_for(world.context)
    assert state.heads[WATCH] == {f"{n:040x}": n for n in (1, 2, 3)}
    # the next round reads nothing before its interval
    world.hub.sent.clear()
    run(overview.round_once(world.context, b"s", 110.0))
    assert reports(world) == []


def test_single_pull_requests_and_the_facts_are_read_when_due(world: World) -> None:
    run(overview.round_once(world.context, b"s", 100.0))
    world.hub.sent.clear()
    state = overview.state_for(world.context)
    world.github.pulls = {5: node(5), 6: node(6, state="CLOSED", closedAt="2026-12-12T12:00:01Z")}
    state.pulls_due[WATCH] = {5: 0.0, 6: 0.0, 99: 0.0}
    state.facts_due.add(WATCH)
    run(overview.round_once(world.context, b"s", 101.0))
    (body,) = reports(world)
    assert {item["state"] for item in body["pulls"]} == {"open", "closed"}
    # an ended pull request carries GitHub's end time for the hub's rule on its first sighting, an open one none
    ends = {item["state"]: item.get("ended_at") for item in body["pulls"]}
    assert ends == {"open": None, "closed": "2026-12-12T12:00:01.000Z"}
    assert state.heads[WATCH][f"{5:040x}"] == 5
    assert f"{6:040x}" not in state.heads[WATCH]
    # a pull request read a moment ago waits for the hub's interval; the facts come next
    state.pulls_due[WATCH] = {5: 0.0}
    world.hub.sent.clear()
    run(overview.round_once(world.context, b"s", 102.0))
    (facts,) = reports(world)
    assert set(facts) == {"read_at", "snapshot"}
    assert state.pulls_due[WATCH] == {5: 0.0}
    run(overview.round_once(world.context, b"s", 107.0))
    assert state.pulls_due[WATCH] == {}


def test_an_unknown_merge_state_is_read_again_on_the_hubs_delays(world: World) -> None:
    """GitHub computes `mergeable` lazily: an open pull request read with UNKNOWN is read again alone after the hub's
    delays (`unknown_retry_s`, each counted from the read before it) until GitHub knows the state, never left for the
    next full read; with the delays used up the next full read takes over and starts them again."""
    world.hub.answers[("GET", overview.TARGET)]["refresh_s"] = 1000
    world.github.pages = [[node(1, mergeable="UNKNOWN"), node(2)]]
    world.github.pulls = {1: node(1, mergeable="UNKNOWN")}
    state = overview.state_for(world.context)
    run(overview.round_once(world.context, b"s", 100.0))
    assert state.pulls_due[WATCH] == {1: 105.0}
    assert overview.pause(state, 100.0) == 5.0
    world.hub.sent.clear()
    run(overview.round_once(world.context, b"s", 104.0))
    assert reports(world) == []
    one = crypto.tag(KEYS["tag"], REPO, 1)
    for at, then in zip((105.0, 120.0, 150.0), (120.0, 150.0, 210.0), strict=True):
        run(overview.round_once(world.context, b"s", at))
        (body,) = reports(world)
        assert [(item["tag"], item["mergeable"]) for item in body["pulls"]] == [(one, "unknown")]
        assert state.pulls_due[WATCH] == {1: then}
        world.hub.sent.clear()
    # the last delay used: nothing more until the next full read
    run(overview.round_once(world.context, b"s", 210.0))
    assert len(reports(world)) == 1
    assert state.pulls_due[WATCH] == {}
    assert state.unknown_reads == {(WATCH, 1): 4}
    run(overview.round_once(world.context, b"s", 900.0))
    assert [name for name, _ in world.github.asked].count("RepoPulls") == 4
    # the next full read starts the delays again; once GitHub knows the state it leaves the re-reads
    run(overview.round_once(world.context, b"s", 1100.0))
    assert state.pulls_due[WATCH] == {1: 1105.0}
    assert state.unknown_reads == {(WATCH, 1): 1}
    world.github.pulls = {1: node(1, mergeable="CONFLICTING")}
    world.hub.sent.clear()
    run(overview.round_once(world.context, b"s", 1105.0))
    (body,) = reports(world)
    assert [item["mergeable"] for item in body["pulls"]] == ["conflict"]
    assert state.pulls_due[WATCH] == {}
    assert state.unknown_reads == {}


def test_only_an_open_unknown_merge_state_is_read_again(world: World) -> None:
    """An event's earlier read stays; an ended pull request (GitHub answers UNKNOWN for it) and one whose state GitHub
    knows are not read again; without the hub's delays nothing is added."""
    state = timed(overview.state_for(world.context))
    state.unknown_retry_s = (5.0, 15.0)
    state.pulls_due[WATCH] = {1: 0.0, 4: 300.0}
    state.unknown_reads[(WATCH, 3)] = 1
    nodes: list[Any] = [
        node(1, mergeable="UNKNOWN"),
        node(2, mergeable="UNKNOWN", state="MERGED"),
        node(3, mergeable="MERGEABLE"),
        node(4, mergeable="UNKNOWN"),
    ]
    overview.unknown_again(state, WATCH, nodes, 100.0)
    assert state.pulls_due[WATCH] == {1: 0.0, 4: 105.0}
    assert state.unknown_reads == {(WATCH, 1): 1, (WATCH, 4): 1}
    state.unknown_retry_s = None
    overview.unknown_again(state, "other", [node(5, mergeable="UNKNOWN")], 100.0)
    assert "other" not in state.pulls_due


def test_a_read_that_fails_is_reported_with_its_code(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.github.error = GitHubError("forbidden")
    run(overview.round_once(world.context, b"s", 100.0))
    assert reports(world)[-1]["error"] == "repo_unreadable"
    world.github.error = GitHubError("unauthorized")
    run(overview.round_once(world.context, b"s", 500.0))
    assert reports(world)[-1]["error"] == "github_not_connected"
    world.github.error = GitHubError("server_error")
    count = len(reports(world))
    run(overview.round_once(world.context, b"s", 900.0))
    assert len(reports(world)) == count
    assert any("read_failed" in line for line in world.context.log.lines)
    world.github.error = None

    async def refused(_request: Any) -> Any:
        raise CheckFailed("github_not_connected", message="no")

    monkeypatch.setattr(identity, "resolve", refused)
    run(overview.round_once(world.context, b"s", 1300.0))
    assert reports(world)[-1]["error"] == "github_not_connected"


def test_the_overview_reads_as_background_work(world: World) -> None:
    """ADR-1051 with ADR-1035: every query of the overview is a read (`graphql_read`) of the type of work `overview`,
    background work nobody waits for; the type of work ends with the query."""
    run(overview.round_once(world.context, b"s", 100.0))
    assert world.github.asked
    assert set(world.github.kinds) == {(overview.KIND, None)}
    assert overview.KIND in quota.BACKGROUND_KINDS
    assert quota.lane_of("POST", overview.KIND) == "write"  # why the reads must not be sent as `graphql`'s POST
    assert quota.lane_of("GET", overview.KIND) == "background"
    assert quota.CALLER.get() == ("other", None)


@pytest.mark.parametrize(("kind", "error"), [("NOT_FOUND", "repo_unreadable"), ("FORBIDDEN", "repo_unreadable")])
def test_an_answer_with_errors_fails_the_query_as_before(world: World, kind: str, error: str) -> None:
    """An error in GitHub's answer fails the whole query, as `client.graphql` did (`client.graphql_failure`)."""
    world.github.errors = [{"type": kind, "message": "no"}]
    run(overview.round_once(world.context, b"s", 100.0))
    assert reports(world)[-1]["error"] == error


def test_an_answer_with_another_error_is_a_failed_read(world: World) -> None:
    world.github.errors = [{"type": "SOMETHING", "message": "no"}]
    run(overview.round_once(world.context, b"s", 100.0))
    assert [body for body in reports(world) if body.get("error")] == []  # not an unreadable repository
    assert any("read_failed" in line for line in world.context.log.lines)


def test_a_repository_github_does_not_answer_and_a_client_that_does_not_open(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing(_query: str, _variables: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return {"repository": None}, []

    monkeypatch.setattr(world.github, "graphql_read", nothing)
    run(overview.round_once(world.context, b"s", 100.0))
    assert reports(world)[-1]["error"] == "repo_unreadable"

    @contextlib.asynccontextmanager
    async def closed(_context: Any, _operation: Any, _data: Any) -> AsyncIterator[Any]:
        raise ops.NotConnected()
        yield  # type: ignore[unreachable]  # the generator form; never reached

    monkeypatch.setattr(ops, "identity_client", closed)
    run(overview.round_once(world.context, b"s", 500.0))
    assert reports(world)[-1]["error"] == "github_not_connected"


def test_without_a_key_of_the_workgroup_the_entry_is_reported(world: World) -> None:
    run(overview.assignment(world.context, b"s", overview.state_for(world.context), 0.0))
    world.held.pop(1)
    world.held[2] = bytes(32)  # a newer epoch alone does not seal for the entry
    run(overview.round_once(world.context, b"s", 10.0))
    assert reports(world)[-1]["error"] == "keys_missing"


def test_a_report_the_hub_refuses_is_logged(world: World) -> None:
    world.hub.answers[("POST", f"{overview.TARGET}/{WATCH}")] = HubTransportError("down")
    run(overview.round_once(world.context, b"s", 100.0))
    assert any("report_failed" in line for line in world.context.log.lines)


def test_the_daemon_runs_rounds_until_it_stops(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[float] = []

    async def round_once(_context: Any, _storage: bytes, now: float) -> None:
        calls.append(now)
        if len(calls) == 2:
            world.context.stopping.set()
        raise RuntimeError("boom")

    async def until(_context: Any, event: asyncio.Event, _seconds: float) -> bool:
        return event.is_set()

    monkeypatch.setattr(overview, "round_once", round_once)
    monkeypatch.setattr(events, "until", until)
    timed(overview.state_for(world.context))
    run(overview.run(world.context))
    assert calls == [1000.0, 1000.0]
    assert sum("round_crashed" in line for line in world.context.log.lines) == 2


def test_the_edges_of_a_round(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    # a fresh daemon makes its state once
    fresh = SimpleNamespace()
    assert overview.state_for(fresh) is overview.state_for(fresh)
    # a hub that refuses the assignment ends the round before any read
    world.hub.answers[("GET", overview.TARGET)] = HubRefusal(403, "forbidden")
    run(overview.round_once(world.context, b"s", 1.0))
    assert world.github.asked == []
    # a repository of several pages is read whole (`test_a_full_read_takes_every_page_github_lists`)
    world.hub.answers[("GET", overview.TARGET)] = {
        "entries": [entry_item()],
        "refresh_s": 60,
        "live_refresh_s": 300,
        "min_interval_s": 5,
        "unknown_retry_s": [5],
    }
    world.github.pages = [[node(1)], [node(2)], [node(3)]]
    # an epoch whose key does not open here is passed over for the link tags
    monkeypatch.setattr(overview, "_epochs", lambda _context, _wg: asyncio.sleep(0, [1, 5]))
    run(overview.round_once(world.context, b"s", 2.0))
    (body,) = reports(world)
    assert len(body["pulls"]) == 3
    assert [link["epoch"] for link in body["pulls"][0]["links"]] == [1]


def test_a_large_repository_is_reported_in_parts(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview, "REPORT_MAX", 2)
    world.github.pages = [[node(1), node(2), node(3), node(4), node(5)]]
    run(overview.round_once(world.context, b"s", 100.0))
    bodies = reports(world)
    assert [len(body["pulls"]) for body in bodies] == [2, 2, 1]
    assert "snapshot" in bodies[0]
    assert all("snapshot" not in body for body in bodies[1:])


def test_the_ended_pull_requests_are_read_in_the_hubs_order_each_once(world: World) -> None:
    """The pull requests the hub holds open but GitHub no longer lists are read in the order the hub sent them, each
    once: the device puts no order of its own on them."""
    world.github.pulls = {9: node(9, state="MERGED"), 8: node(8, state="CLOSED")}
    world.hub.answers[("GET", overview.TARGET)]["entries"] = [
        entry_item(open=[open_item(9), open_item(1), open_item(8), open_item(9)])
    ]
    run(overview.round_once(world.context, b"s", 100.0))
    (asked,) = [variables for name, variables in world.github.asked if name == "RepoPulls"]
    assert {key: value for key, value in asked.items() if key[0] == "n" and key[1:].isdigit()} == {"n0": 9, "n1": 8}


def test_a_full_read_takes_every_page_github_lists(world: World) -> None:
    """A repository with more open pull requests than 20 pages of 100 (the former cut of the reader): every page is
    read and every pull request reported, none left out silently."""
    world.github.pages = [[node(page * 100 + item) for item in range(1, 101)] for page in range(25)]
    run(overview.round_once(world.context, b"s", 100.0))
    asked = [variables["after"] for name, variables in world.github.asked if name == "RepoOverview"]
    assert asked == [None, *(str(index) for index in range(1, 25))]
    assert sum(len(body["pulls"]) for body in reports(world)) == 2500


def test_a_page_whose_cursor_does_not_move_ends_the_read() -> None:
    """A GitHub answer out of form - a next page with the cursor just asked - ends the read instead of asking the same
    page again."""

    class Stuck:
        def __init__(self) -> None:
            self.asked: list[Any] = []

        async def graphql_read(
            self, _query: str, variables: dict[str, Any]
        ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
            self.asked.append(variables["after"])
            page = {"pageInfo": {"hasNextPage": True, "endCursor": "c"}, "nodes": [node(len(self.asked))]}
            return {"repository": {**FACTS, "pullRequests": page}}, []

    stuck = Stuck()
    facts, nodes = run(overview.read_full(stuck, "o/r"))  # type: ignore[arg-type]
    assert stuck.asked == [None, "c"]
    assert [item["number"] for item in nodes] == [1, 2]
    assert facts == overview.facts_of(FACTS)


def test_every_due_pull_request_is_read_in_batches(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    run(overview.round_once(world.context, b"s", 100.0))
    world.hub.sent.clear()
    monkeypatch.setattr(overview, "BATCH", 2)
    world.github.pulls = {n: node(n) for n in (5, 6, 7)}
    overview.state_for(world.context).pulls_due[WATCH] = {5: 0.0, 6: 0.0, 7: 0.0}
    run(overview.round_once(world.context, b"s", 101.0))
    (body,) = reports(world)
    assert len(body["pulls"]) == 3
    assert [name for name, _ in world.github.asked][-2:] == ["RepoPulls", "RepoPulls"]


def test_a_body_too_large_is_sealed_short(world: World) -> None:
    world.github.pages = [[node(1, title="\x01" * 300, headRefName="h" * 255, baseRefName="develop")]]
    run(overview.round_once(world.context, b"s", 100.0))
    (body,) = reports(world)
    (item,) = body["pulls"]
    opened = crypto.open_pull(KEYS, watch_id=WATCH, epoch=1, pull_tag=item["tag"], sealed=item["sealed"])
    assert (opened["title"], opened["head"]) == ("\x01" * overview.SHORT, "h" * overview.SHORT)


def test_the_daemon_waits_without_a_hub(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview, "runtime", lambda _context: None)

    async def until(_context: Any, _event: asyncio.Event, seconds: float) -> bool:
        raise AssertionError("no time of the device's own before the hub's first assignment")

    monkeypatch.setattr(events, "until", until)
    state = overview.state_for(world.context)

    async def scenario() -> None:
        daemon = asyncio.ensure_future(overview.run(world.context))
        await asyncio.sleep(0)
        # it waits for the hub's hint: a hint wakes it for one more round, the end of the runner ends it
        state.wake.set()
        await asyncio.sleep(0)
        world.context.stopping.set()
        await asyncio.wait_for(daemon, 1)

    run(scenario())
    assert world.hub.sent == []


def test_the_live_interval_and_the_key_store(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    state = timed(overview.state_for(world.context))
    entry = overview.Entry(WATCH, ORG, WG, 1, ADMIN, REPO, [])
    live = SimpleNamespace(cache=SimpleNamespace(is_live=lambda _repo, _now: True), wall=lambda: 1.0)
    monkeypatch.setattr(github_client, "settings_for", lambda _context: live)
    assert overview._interval(world.context, state, entry) == 300.0
    assert overview._time().endswith("Z")
    assert len(overview._time()) == 24


def test_the_key_store_of_the_device(store_dsn: str) -> None:
    """`_key` and `_epochs` read the device's own store (`runner.scope_key` of the migrated runner database): the
    epochs of the workgroup in order, a key that opens with the storage key, none for an epoch it does not hold or a
    key sealed under another storage key."""

    async def body() -> None:
        async with Rig(store_dsn).env() as env:
            storage = env.sync.storage_key
            context = SimpleNamespace(pool=env.pool)
            async with session(env.pool) as conn:
                await store_scope_key(conn, storage, ("wg", WG, 3), bytes([3]) * 32, source="wrap")
                await store_scope_key(conn, storage, ("wg", WG, 1), bytes([1]) * 32, source="wrap")
                await store_scope_key(conn, bytes(32), ("wg", WG, 5), bytes([5]) * 32, source="wrap")
                await store_scope_key(conn, storage, ("wg", ORG, 2), bytes([2]) * 32, source="wrap")
            assert await overview._epochs(context, WG) == [1, 3, 5]
            assert await overview._key(context, storage, WG, 1) == bytes([1]) * 32
            assert await overview._key(context, storage, WG, 2) is None
            assert await overview._key(context, storage, WG, 5) is None  # sealed under another storage key

    run(body())
