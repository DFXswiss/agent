"""U-RUN-github ADR-1316 work package P3: the watch's state comes from the hub (`agent_runner.github.watch`, step 2) -
a link whose core pull request the hub serves takes the hub's state of it as it is and reads none of it at GitHub; the
device reads GitHub only where the hub asks for it (the title and text while `text_due`, from the round's GraphQL batch
where it holds what the judgement reads, ADR-2032; a conflict is told with no read since ADR-1316 P9a); the report
names the pull request of a core link in the clear, with the hub's mark of a judgement it asked for; a link the hub
does not cover (another organization) is read at GitHub as before, a covered one without the hub's state (also one
whose name the hub's records do not tie to the task) nowhere.

Red on the old state: every round read every linked pull request at GitHub (`GET /pulls/{n}` and the base tip) with
the task's identity, the device decided the state of a covered link from the hub's row itself, and it decided itself
when the title and text were judged again.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto import prnotice
from agent_runner.github import merge_base, ops, pull_text, pullbatch, pulls, stand_in, text_rules, watch
from agent_runner.github.client import GitHubError
from agent_runner.sessions import records
from agent_runner.sync.http import HubTransportError

from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, run10
from .test_merge_base import repo, world
from .test_watch import NOTICE, assign, checked_out, conflicting, rows, wg_key, with_hub
from .test_watch import Hub as WatchHub
from .watch_kit import SIGNED, guest, state

MARK, NEWER = "a" * 64, "b" * 64


@dataclass
class Hub:
    """The hub's two routes of the watch, with the answer's `core_repos` (None: an older hub that sends none)."""

    items: list[dict[str, Any]] = field(default_factory=list)
    reports: list[dict[str, Any]] = field(default_factory=list)
    core_repos: list[str] | None = field(default_factory=lambda: [REPO.lower()])
    down: bool = False

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        assert path == watch.TARGET
        if self.down:
            raise HubTransportError("unreachable")
        if method == "GET":
            answer: dict[str, Any] = {"items": self.items, "notices": []}
            if self.core_repos is not None:
                answer["core_repos"] = self.core_repos
            return answer
        self.reports += body["items"]
        return {"items": [{**{k: item[k] for k in ("wg_id", "epoch", "tag")}, "found": True} for item in body["items"]]}


class CoreHub(WatchHub):
    """`test_watch`'s double of the hub's two routes, whose answer names the repository as one the hub serves
    (`core_repos`), so `assign` and `with_hub` take it as it is."""

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        answer = await super().request(method, path, body)
        if method == "GET":
            answer["core_repos"] = [REPO.lower()]
        return answer


def hub_pull(github: Any, **changes: Any) -> dict[str, Any]:
    """The hub's state of pull request #1 as the double holds it now: `clean`, its text due."""
    return {
        "repo": REPO.lower(),
        "number": 1,
        "state": "clean",
        "head": "feature",
        "head_sha": repo(github).branch("feature"),
        "base": "main",
        "base_sha": None,
        "text_due": True,
        "text_mark": MARK,
        **changes,
    }


def counted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every client of a GitHub identity the watch opens (its reads at GitHub go through one)."""
    opened: list[str] = []
    real = ops.identity_client

    def counting(*args: Any, **kwargs: Any) -> Any:
        opened.append("client")
        return real(*args, **kwargs)

    monkeypatch.setattr(ops, "identity_client", counting)
    return opened


def core(hub: Hub | WatchHub, pull: dict[str, Any] | None) -> None:
    hub.items[0]["core"] = True
    if pull is None:
        hub.items[0].pop("pull", None)
    else:
        hub.items[0]["pull"] = pull


def test_the_hubs_state_is_reported_and_github_is_read_only_when_the_hub_asks(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)  # type: ignore[arg-type]
    files = guest(tmp_path)
    opened = counted(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)  # type: ignore[arg-type]
        core(hub, hub_pull(github))
        opened.clear()  # the checkout above used a client too
        assert await watch.run_once(deliverer) == 1
        # the state is the hub's; the hub asks for the title and text, which reads the pull request, and the judgement
        # goes back with the hub's mark
        report = hub.reports[-1]
        assert (report["state"], report["pull"]) == ("clean", {"repo": REPO.lower(), "number": 1, "text_mark": MARK})
        assert opened == ["client"]
        # the hub asks for nothing: nothing is read at GitHub at all, and no mark is named
        core(hub, hub_pull(github, text_due=False))
        assert await watch.run_once(deliverer) == 1
        assert (hub.reports[-1]["state"], hub.reports[-1]["pull"], opened) == (
            "clean",
            {"repo": REPO.lower(), "number": 1},
            ["client"],
        )
        # the hub's `checking`: reported as it is, with `pending`, still nothing read here
        core(hub, hub_pull(github, state="checking", text_due=False))
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["state"], hub.reports[-1]["reason"], opened) == ("checking", "pending", ["client"])
        # the hub asks again (an edit moved its mark): judged again, with a read
        core(hub, hub_pull(github, text_mark=NEWER))
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["pull"]["text_mark"], opened) == (NEWER, ["client", "client"])
        for ended in ("merged", "closed"):
            core(hub, hub_pull(github, state=ended, text_due=False))
            await watch.run_once(deliverer)
            assert (hub.reports[-1]["state"], len(opened)) == (ended, 2)
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_due_text_is_read_from_the_rounds_query_also_before_github_settled_the_pull_request(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-809 section 3 for the read of step 10: a link with the hub's state whose title and text are due names
    itself to the round's GraphQL batch only once its identity is picked (`pullbatch.want`), never by repository in
    `run_once`. In the first round GitHub has not settled its merge state, so the query names no count of changed files
    (`pullbatch.pull` with `text`): the text is new, so the query is asked again for the count (`pulls.read_counted`)
    and nothing is read with REST (ADR-2032 S11); the next round takes the pull request and the base tip from its one
    query. The judgement goes back with the hub's mark both
    times, and a round the hub asks for nothing sends no query.

    Red on the old state: `run_once` named every due covered link by repository, so every key's query asked for it,
    and the text was judged from an answer GitHub had not settled."""
    github = start_github(world=world())
    hub = CoreHub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    by_repository: list[tuple[str, int]] = []
    real_want = pullbatch.Batch.want

    def want(batch: pullbatch.Batch, repo: str, number: int) -> None:
        by_repository.append((repo, number))
        real_want(batch, repo, number)

    monkeypatch.setattr(pullbatch.Batch, "want", want)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        core(hub, hub_pull(github))
        before = len(r.journal())
        await watch.run_once(deliverer)
        first = r.journal()[before:]
        assert first.count("POST /graphql") == 2  # not settled yet: the query again, never REST
        assert f"GET /repos/{REPO}/pulls/1" not in first
        assert hub.reports[-1]["pull"]["text_mark"] == MARK
        core(hub, hub_pull(github, text_mark=NEWER))
        before = len(r.journal())
        await watch.run_once(deliverer)
        second = r.journal()[before:]
        assert second[0] == "POST /graphql"
        assert f"GET /repos/{REPO}/pulls/1" not in second
        assert [path for path in second if "/git/ref/heads/" in path] == []
        assert hub.reports[-1]["pull"]["text_mark"] == NEWER
        assert by_repository == []
        core(hub, hub_pull(github, text_mark=NEWER, text_due=False))
        before = len(r.journal())
        await watch.run_once(deliverer)
        assert "POST /graphql" not in r.journal()[before:]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_of_the_hubs_state_is_told_without_any_read(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A conflict the hub names needs no merge of the device to confirm it and no read at all (ADR-1316 P9a: the
    branch keeper's merge that named its files left the runner): the first round reports it on the base tip the hub
    names, and its notice names the pull request and that tip (a failed session: sealed for the hub). The hub asks for
    no text: no client is opened."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)  # type: ignore[arg-type]
    files = guest(tmp_path)
    opened = counted(monkeypatch)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "failed")
        tag = await assign(r, hub, sid, state_name="failed")  # type: ignore[arg-type]
        tip = repo(github).branch("main")
        core(hub, hub_pull(github, state="conflict", base_sha=tip, text_due=False))

        async def no_read(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("a conflict the hub names reads nothing at GitHub")

        monkeypatch.setattr(merge_base, "_tip", no_read)
        monkeypatch.setattr(pulls, "read_pull", no_read)
        opened.clear()  # the checkout above used a client too
        await watch.run_once(deliverer)
        report = hub.reports[-1]
        assert (report["state"], report["told_session_id"], "text" in report) == ("conflict", None, False)
        assert opened == []
        expected = prnotice.conflict_key(
            prnotice.conflict_mac_key(await wg_key(r)), head_sha=repo(github).branch("feature"), tag=tag
        )
        assert report["conflict_key"] == expected
        _actor, _conflict, text = prnotice.open_notice(
            prnotice.notice_key(await wg_key(r)), wg_id=WG, epoch=1, tag=tag, task_id=TASK, sealed=report["notice"]
        )
        assert text.startswith(NOTICE)
        assert f"it conflicts with main at {tip[:12]}." in text
        assert [row[:2] for row in await rows(r)] == [("conflict", [])]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize(
    "case",
    [
        (lambda item: item.update(pull={**item["pull"], "number": 2}), True),  # another pull request: not trusted
        (lambda item: item.update(pull={**item["pull"], "state": "draft"}), True),  # out of form
        (lambda item: item.pop("pull"), True),  # the hub serves no state of it (yet)
        # an older hub (#1968) marks a name its records do not tie to the task `unbound`: still no device fallback, the
        # hub names its own reason (`untied`) past the bound
        (lambda item: (item.pop("pull"), item.update(unbound=True)), True),
        # another organization: the hub's coordination does not cover it, and nothing is named in the clear
        (lambda item: (item.update(core=False), item.pop("pull")), False),
    ],
)
def test_a_link_without_the_hubs_state_is_read_only_where_the_hub_does_not_cover_it(
    store_dsn: str,
    start_github: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[Callable[[dict[str, Any]], object], bool],
) -> None:
    """A covered link without the hub's state is `checking` and read nowhere (ADR-1316 section 5, no device fallback),
    also one an older hub marks `unbound`, and it keeps naming its pull request, so the hub serves it once its records
    tie it to the task; a link the hub's coordination does not cover (D-2) is read at GitHub as before."""
    change, covered = case
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)  # type: ignore[arg-type]
    files = guest(tmp_path)
    opened = counted(monkeypatch)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)  # type: ignore[arg-type]
        core(hub, hub_pull(github))  # the hub's state says clean ...
        change(hub.items[0])
        opened.clear()  # the checkout above used a client too
        await watch.run_once(deliverer)
        report = hub.reports[-1]
        if covered:  # ... but it is not taken, and nothing is read at GitHub instead
            assert (opened, report["state"], report["reason"]) == ([], "checking", "pending")
            assert report["pull"] == {"repo": REPO.lower(), "number": 1}
        else:  # ... the round reads the pull request at GitHub, which reports the conflict
            assert opened == ["client"]
            assert report["state"] in ("checking", "conflict")
            assert "pull" not in report  # nothing of another organization is named in the clear

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_hub_that_lists_no_core_repositories_is_named_no_pull_request(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older hub sends no `core_repos` and refuses `pull` (`extra` fields are forbidden); a repository the hub does
    not list is never named either."""
    github = start_github(world=world())
    hub = Hub(core_repos=None)
    with_hub(monkeypatch, hub)  # type: ignore[arg-type]
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)  # type: ignore[arg-type]
        core(hub, None)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        assert "pull" not in hub.reports[-1]
        hub.core_repos = ["octo-org/other"]
        await watch.run_once(deliverer)
        assert "pull" not in hub.reports[-1]
        hub.core_repos = [REPO.upper()]  # the hub's list is lower case; any case of it matches
        await watch.run_once(deliverer)
        assert hub.reports[-1]["pull"] == {"repo": REPO.lower(), "number": 1}
        assert hub.reports[-1]["state"] == "checking"  # covered, without the hub's state yet: read nowhere

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_round_keeps_the_merge_the_hub_names_for_the_outcome_round(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2032 (the hub's switch `rounds_from_hub`): `run_once` keeps the merge an item's `pull` names with `ended_at`
    and the hub's `served_until` (`_keep_served`), so the outcome round of the same daemon takes it with GitHub's time
    and reads nothing until that time (`served_outcome`); an item without `served_until` (an older hub, the switch off)
    leaves nothing for it."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)  # type: ignore[arg-type]
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)  # type: ignore[arg-type]
        item = hub.items[0]
        key = (str(item["wg_id"]), int(item["epoch"]), str(item["tag"]))
        core(hub, hub_pull(github, state="merged", text_due=False))
        await watch.run_once(deliverer)
        now = datetime.fromtimestamp(deliverer.env.wall(), UTC)
        assert watch.served_outcome(deliverer.env.context, key, now) is None
        until = (now + timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%S.000Z")  # the hub's time, a minute ahead
        ended = {"ended_at": "2026-12-23T09:00:00.000Z", "served_until": until}
        core(hub, hub_pull(github, state="merged", text_due=False, **ended))
        await watch.run_once(deliverer)
        now = datetime.fromtimestamp(deliverer.env.wall(), UTC)
        at = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
        assert watch.served_outcome(deliverer.env.context, key, now) == ("merged", at)
        assert watch.served_outcome(deliverer.env.context, key, now + timedelta(seconds=120)) is None  # past it

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


# -- the functions of step 2, branch by branch -------------------------------------------------------------------------

SHA = "c" * 40


def pull_value(**changes: Any) -> dict[str, Any]:
    return {
        "repo": "Octo-Org/Hello",
        "number": 1,
        "state": "conflict",
        "head": "feature",
        "head_sha": SHA,
        "base": "main",
        "base_sha": SHA,
        "text_due": False,
        "text_mark": MARK,
        **changes,
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"repo": "octo-org/other"},
        {"number": 7},
        {"state": "open"},
        {"state": ["conflict"]},
        {"head": "bad..ref"},
        {"base": ""},
        {"head_sha": "short"},
        {"text_due": "yes"},
        {"text_mark": "short"},
        {"base_sha": None},  # a conflict names its tip
        {"base_sha": "short"},
        {"state": "clean"},  # no other state names a tip
        {"number": "x"},
    ],
)
def test_a_pull_out_of_form_or_of_another_pull_request_is_ignored(changes: dict[str, Any]) -> None:
    assert watch._hub_pull(pull_value(**changes), "octo-org/hello", 1) is None


def test_a_pull_in_form_is_taken_as_the_hub_sent_it() -> None:
    assert watch._hub_pull("none", "octo-org/hello", 1) is None
    assert watch._hub_pull({"repo": "octo-org/hello"}, "octo-org/hello", 1) is None  # a field missing
    found = watch._hub_pull(pull_value(), "octo-org/hello", 1)
    assert found == watch.HubPull("conflict", "feature", SHA, "main", SHA, False, MARK)
    assert found.as_pull() == {"head": {"ref": "feature", "sha": SHA}, "base": {"ref": "main"}}
    clean = watch._hub_pull(pull_value(state="clean", base_sha=None, text_due=True), "octo-org/hello", 1)
    assert clean is not None
    assert (clean.state, clean.base_sha, clean.text_due) == ("clean", None, True)


def link(**changes: Any) -> watch.Link:
    base = watch.Link(WG, 1, "t", TASK, "s", "Octo-Org/Hello", 1, None, b"k", b"m")
    return watch.Link(**{**base.__dict__, **changes})


def test_which_links_are_covered_named_and_read_at_github() -> None:
    repos = frozenset({"octo-org/hello"})
    hub = watch.HubPull("clean", "feature", SHA, "main", None, False, MARK)
    assert watch._covered(link(core=True), repos)
    assert not watch._covered(link(core=True), None)
    assert not watch._covered(link(core=False), repos)
    assert not watch._covered(link(core=True, repo="octo-org/other"), repos)
    assert not watch._reads_github(link(core=True), repos)  # covered, no state: read nowhere
    assert not watch._reads_github(link(core=True, hub=hub), repos)
    assert not watch._reads_github(link(core=False, hub=hub), repos)  # the hub's state wins
    assert watch._reads_github(link(core=False), repos)
    assert watch._pull_named(link(core=True), repos) == {"repo": "octo-org/hello", "number": 1}
    assert watch._pull_named(link(core=False), repos) is None
    found = watch.Found(watch.CLEAN, text_mark=MARK)
    assert watch._item(link(core=True), found, "s", repos)["pull"] == {
        "repo": "octo-org/hello",
        "number": 1,
        "text_mark": MARK,
    }
    assert "pull" not in watch._item(link(core=False), found, "s", repos)


class Env:
    """A session environment of the functions of step 2: a context, a log, a database that only takes the end of a
    conflict's rows on a clean read (`watch._clean`; every read is replaced)."""

    def __init__(self) -> None:
        self.context = SimpleNamespace()
        self.desired: dict[str, Any] = {}
        self.lines: list[str] = []

    def log(self, text: str) -> None:
        self.lines.append(text)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Any]:
        async def execute(sql: str, _params: Any) -> None:
            assert sql in (watch.ROW_LOCK, watch.SETTLE_ROWS)

        yield SimpleNamespace(execute=execute)


@dataclass
class Fakes:
    """What the round calls instead of the real reads, and what it was asked."""

    session: Any = field(default_factory=lambda: SimpleNamespace(id="s", state="idle"))
    scope: Any = "ok"
    low: bool = False
    connected: bool = True
    text: Any = "own"
    moved: bool = False
    calls: list[str] = field(default_factory=list)


def faked(monkeypatch: pytest.MonkeyPatch, fakes: Fakes) -> SimpleNamespace:
    env = Env()

    async def get(_conn: Any, _sid: str) -> Any:
        return fakes.session

    async def scope(_env: Any, _session: Any, _repo: str) -> Any:
        if isinstance(fakes.scope, BaseException):
            raise fakes.scope
        return "scoped", "data"

    @asynccontextmanager
    async def client(*_args: Any) -> AsyncIterator[Any]:
        if not fakes.connected:
            raise ops.NotConnected("no connection")
        yield SimpleNamespace(low=lambda: fakes.low)

    async def read_pull(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        fakes.calls.append("read")
        return {"head": {"ref": "feature", "sha": SHA, "repo": {"full_name": "Octo-Org/Hello"}}}

    async def text_round(*_args: Any, **_kwargs: Any) -> str | None:
        fakes.calls.append("text")
        if isinstance(fakes.text, BaseException):
            raise fakes.text
        return None if fakes.text is None else str(fakes.text)

    async def deliver(*_args: Any, **kwargs: Any) -> None:
        fakes.calls.append(f"deliver {kwargs['base_sha']} {kwargs['head_sha']} {kwargs['item'].key()}")

    async def tell(*_args: Any, **kwargs: Any) -> None:
        fakes.calls.append(f"retell report={kwargs['report']}")

    async def moved(_env: Any, item: watch.Candidate, head_sha: str) -> bool:
        fakes.calls.append(f"moved {head_sha}")
        return fakes.moved

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(watch, "_scope", scope)
    monkeypatch.setattr(ops, "identity_client", client)
    monkeypatch.setattr(pulls, "read_pull", read_pull)
    monkeypatch.setattr(watch, "_text_round", text_round)
    monkeypatch.setattr(watch, "_deliver", deliver)
    monkeypatch.setattr(watch, "_text_tell", tell)
    monkeypatch.setattr(watch, "moved", moved)
    return SimpleNamespace(env=env)


def synced(test: Callable[..., Coroutine[Any, Any, None]]) -> Callable[..., None]:
    """An async test run to its end in a loop of its own (pytest takes the fixtures of `test`'s signature)."""

    @functools.wraps(test)
    def run(*args: Any, **kwargs: Any) -> None:
        asyncio.run(test(*args, **kwargs))

    return run


def hubbed(state: str = "clean", *, due: bool = False) -> watch.HubPull:
    return watch.HubPull(state, "feature", SHA, "main", SHA if state == watch.CONFLICT else None, due, MARK)


async def round_of(deliverer: Any, hub: watch.HubPull, **changes: Any) -> watch.Found:
    return await watch._hub_round(deliverer, link(core=True, hub=hub, **changes), hub)


@synced
async def test_a_due_text_names_its_pull_request_only_for_the_key_of_the_picked_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-809 section 3 for the read of step 10: a link with the hub's state names its pull request to the round's
    batch only once `_scope` picked its identity and its client exists, for that client's key alone (`pullbatch.want`);
    a link whose identity is ruled out, one with a low quota and one whose text is not due name nothing, and nothing is
    named by repository alone (`Batch.wanted`)."""
    fakes = Fakes()
    deliverer = faked(monkeypatch, fakes)
    keys = iter(["key-a", "key-b"])

    @asynccontextmanager
    async def keyed(*_args: Any) -> AsyncIterator[Any]:
        yield SimpleNamespace(low=lambda: fakes.low, cache_key=next(keys))

    monkeypatch.setattr(ops, "identity_client", keyed)
    batch = pullbatch.Batch()
    with pullbatch.running(batch):
        await round_of(deliverer, hubbed(due=True))
        await round_of(deliverer, hubbed(due=True), number=2)
        await round_of(deliverer, hubbed(), number=3)  # the hub asks for no text: no client, nothing named
        fakes.scope = stand_in.Skip("owner_gone")
        await round_of(deliverer, hubbed(due=True), number=4)
        fakes.scope, fakes.low, keys = "ok", True, iter(["key-c"])
        await round_of(deliverer, hubbed(due=True), number=5)
    assert batch.wanted == {}
    assert batch.keyed == {("key-a", "octo-org/hello"): {1}, ("key-b", "octo-org/hello"): {2}}
    assert fakes.calls == ["read", "text", "read", "text"]


@pytest.mark.parametrize("ended", [watch.MERGED, watch.CLOSED])
@synced
async def test_an_ended_pull_request_is_reported_with_nothing_read(monkeypatch: pytest.MonkeyPatch, ended: str) -> None:
    fakes = Fakes(session=None)
    found = await round_of(faked(monkeypatch, fakes), hubbed(ended, due=True))
    assert (found.state, found.reason, fakes.calls) == (ended, None, [])


@pytest.mark.parametrize("state", [watch.CLEAN, watch.CONFLICT])
@synced
async def test_a_session_this_device_does_not_hold_is_not_opened(monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    fakes = Fakes(session=None)
    found = await round_of(faked(monkeypatch, fakes), hubbed(state, due=True))
    assert (found.state, found.reason, fakes.calls) == (watch.CHECKING, watch.REASON_UNOPENED, [])


@synced
async def test_the_hubs_checking_and_clean_are_reported_with_the_last_judgement_handed_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fakes = Fakes()
    deliverer = faked(monkeypatch, fakes)
    found = await round_of(deliverer, hubbed(watch.CHECKING))
    assert (found.state, found.reason, fakes.calls) == (watch.CHECKING, watch.REASON_PENDING, [])
    kept = watch.memory(deliverer.env.context)
    key = link().candidate_key
    kept.texts[key] = ("key", [], datetime.now(UTC))
    found = await round_of(deliverer, hubbed())
    assert (found.state, fakes.calls) == (watch.CLEAN, [])  # no own key of the hub's way: nothing handed again
    kept.text_own[key] = "own"
    found = await round_of(deliverer, hubbed())
    assert (found.state, found.text_mark, fakes.calls) == (watch.CLEAN, None, ["retell report=False"])
    assert kept.clean_at[key] <= datetime.now(UTC)


@synced
async def test_the_title_and_text_are_read_only_when_the_hub_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    fakes = Fakes()
    deliverer = faked(monkeypatch, fakes)
    found = await round_of(deliverer, hubbed(due=True))
    assert (found.state, found.text_mark, fakes.calls) == (watch.CLEAN, MARK, ["read", "text"])
    assert watch.memory(deliverer.env.context).text_own[link().candidate_key] == "own"
    # not judged this round (the rule did not read): no mark, the hub asks again
    fakes.calls.clear()
    fakes.text = None
    found = await round_of(deliverer, hubbed(due=True))
    assert (found.text_mark, fakes.calls) == (None, ["read", "text"])
    # a failure of the text ends only the text
    fakes.calls.clear()
    fakes.text = RuntimeError("boom")
    found = await round_of(deliverer, hubbed(due=True))
    assert (found.state, found.text_mark, fakes.calls) == (watch.CLEAN, None, ["read", "text"])
    assert deliverer.env.lines[-1].endswith("text_failed session_id=s error=RuntimeError")


@synced
async def test_a_conflict_is_told_on_the_hubs_tip_with_no_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1316 P9a: the conflict the hub names is handed to `_deliver` on its tip and head with no read and no client;
    a pull request the task opened from its own fork (`Memory.own_forks`) and moved into the repository (`moved` on the
    hub's head) is `checking` and told nothing; `moved` is asked only for such a pull request."""
    fakes = Fakes()
    deliverer = faked(monkeypatch, fakes)
    key = link().candidate_key
    told = f"deliver {SHA} {SHA} {key}"
    found = await round_of(deliverer, hubbed(watch.CONFLICT))
    assert (found.state, fakes.calls) == (watch.CONFLICT, [told])
    watch.memory(deliverer.env.context).own_forks[key] = "taskbot/hello"
    fakes.calls.clear()
    found = await round_of(deliverer, hubbed(watch.CONFLICT))
    assert (found.state, fakes.calls) == (watch.CONFLICT, [f"moved {SHA}", told])
    fakes.calls.clear()
    fakes.moved = True
    found = await round_of(deliverer, hubbed(watch.CONFLICT))
    assert (found.state, found.reason, fakes.calls) == (watch.CHECKING, None, [f"moved {SHA}"])
    # the text the hub asks for is read first; the conflict is told all the same
    fakes.calls.clear()
    fakes.moved = False
    found = await round_of(deliverer, hubbed(watch.CONFLICT, due=True))
    assert fakes.calls == ["read", "text", f"moved {SHA}", told]


@pytest.mark.parametrize("state", [watch.CLEAN, watch.CONFLICT])
@synced
async def test_what_ends_the_text_read_never_ends_the_state(monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """A skip of the identity, a low quota or no connection ends only the read of the title and text the hub asked for
    (logged); the state is reported as the hub sent it, and a conflict is told all the same (no read needs it)."""
    for fakes, logged in (
        (Fakes(low=True), None),
        (Fakes(connected=False), "text_failed session_id=s error=NotConnected"),
        (Fakes(scope=stand_in.Skip("owner_gone")), "text_skipped session_id=s reason=owner_gone"),
    ):
        deliverer = faked(monkeypatch, fakes)
        found = await round_of(deliverer, hubbed(state, due=True))
        assert (found.state, found.reason, found.text_mark) == (state, None, None)
        assert fakes.calls == ([f"deliver {SHA} {SHA} {link().candidate_key}"] if state == watch.CONFLICT else [])
        assert deliverer.env.lines == ([] if logged is None else [f"runner.github watch {logged}"])


@synced
async def test_a_judgement_handed_again_reports_no_codes() -> None:
    """`_text_tell` with `report` false (`_hub_retell`): the codes stay unreported, the hub keeps its judgement; a text
    told before is not handed again."""
    deliverer = SimpleNamespace(env=Env())
    found = watch.Found(watch.CLEAN)
    broken = [text_rules.Broken("title_prefix", "the title")]
    told = "own:title_prefix"
    watch.memory(deliverer.env.context).text_told[link().candidate_key] = told
    session = SimpleNamespace(id="s", state="idle")
    judged = ("key", broken, datetime.now(UTC))
    await watch._text_tell(deliverer, session, link(), found, judged=judged, own="own", report=False)  # type: ignore[arg-type]
    assert found.text_codes is None
    await watch._text_tell(deliverer, session, link(), found, judged=judged, own="own")  # type: ignore[arg-type]
    assert found.text_codes == ["title_prefix"]


def test_a_new_conflict_read_at_github_is_confirmed_by_a_second_report_in_a_row() -> None:
    """`_confirmed` (step 2a): the first report of a new conflict on a base tip and head is remembered, the second one
    on the same tip and head confirms it and is forgotten, on other tips the third one; another head starts again."""
    context = SimpleNamespace()
    item = watch.Candidate("s", "Octo-Org/Hello", 1)
    assert watch._confirmed(context, item, "d" * 40, "e" * 40) is False
    assert watch._confirmed(context, item, "d" * 40, "f" * 40) is False  # another head: a first report again
    assert watch._confirmed(context, item, "d" * 40, "f" * 40) is True
    assert watch._unconfirmed(context) == {}
    assert watch._confirmed(context, item, "d" * 40, "f" * 40) is False
    assert watch._confirmed(context, item, "a" * 40, "f" * 40) is False  # another tip: it may be the answer of before
    assert watch._confirmed(context, item, "b" * 40, "f" * 40) is True
    assert watch._unconfirmed(context) == {}


# -- the count of changed files GitHub has not named yet (ADR-2032 S11) ------------------------------------------------


def unsettled(title: str = "T", base: str = "main", *, counted: int | None = None) -> dict[str, Any]:
    head = {"ref": "feature", "sha": SHA, "repo": {"full_name": "octo-org/hello"}}
    pull = {"number": 1, "state": "open", "head": head, "base": {"ref": base, "sha": SHA}, "title": title}
    return {**pull, "body": None, "user": {"type": "User"}, "changed_files": counted}


@synced
async def test_a_text_judged_before_needs_no_count_and_a_new_one_reads_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A text judged before under the same key costs no read while GitHub has not counted the changed files; a new one
    is judged on the pull request read with its count, under that pull request's own key; a read that fails or a pull
    request retargeted meanwhile is judged in a later round."""
    deliverer = faked(monkeypatch, Fakes())
    monkeypatch.undo()
    counts: list[Any] = []
    judged: list[Any] = []

    async def tip(*_args: Any) -> str:
        return SHA

    async def rule_of(*_args: Any) -> tuple[Any, str]:
        return "rule", "digest"

    async def read_counted(*_args: Any) -> dict[str, Any]:
        found = counts.pop(0)
        if isinstance(found, BaseException):
            raise found
        return dict(found)

    async def facts_of(_client: Any, _repo: str, _number: int, pull: Any, *, rule: Any) -> Any:
        judged.append((pull["title"], pull["changed_files"], rule))
        return "facts"

    async def tell(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(merge_base, "_tip", tip)
    monkeypatch.setattr(watch, "_rule_of", rule_of)
    monkeypatch.setattr(pulls, "read_counted", read_counted)
    monkeypatch.setattr(pull_text, "facts_of", facts_of)
    monkeypatch.setattr(pull_text, "written", lambda _facts: False)
    monkeypatch.setattr(watch, "_text_tell", tell)

    async def read(pull: dict[str, Any]) -> str | None:
        found = watch.Found(watch.CLEAN)
        client: Any = SimpleNamespace(cache_key="key")
        session: Any = SimpleNamespace(id="s", state="idle")
        return await watch._text_round(deliverer, client, session, link(), pull=pull, found=found)

    counts += [GitHubError("unreachable"), unsettled(base="other", counted=3), unsettled("Newer", counted=3)]
    assert await read(unsettled()) is None
    assert await read(unsettled()) is None
    assert judged == []
    assert await read(unsettled()) == watch._text_key(unsettled("Newer"), "")
    assert judged == [("Newer", 3, "rule")]
    assert await read(unsettled("Newer")) == watch._text_key(unsettled("Newer"), "")  # judged before: no count read
    assert (len(judged), counts) == (1, [])
