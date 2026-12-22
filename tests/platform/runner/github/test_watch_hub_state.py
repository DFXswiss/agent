"""U-RUN-github ADR-1316 work package P3: the watch's state comes from the hub (`agent_runner.github.watch`, step 2) -
a link whose core pull request the hub serves takes the hub's state of it as it is and reads none of it at GitHub; the
device reads GitHub only where the hub asks for it (the files and notice of a conflict, the title and text while
`text_due`); the report names the pull request of a core link in the clear, with the hub's mark of a judgement it asked
for; a link the hub does not cover (another organization) is read at GitHub as before, a covered one without the
hub's state (also one whose name the hub's records do not tie to the task) nowhere.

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
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import bulkio
from agent_runner.crypto import prnotice
from agent_runner.github import keeper, merge_base, ops, pulls, text_rules, watch
from agent_runner.operations.extensions import CheckFailed
from agent_runner.sessions import records
from agent_runner.sync.http import HubTransportError

from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, run10
from .test_keeper import SIGNED, guest, state
from .test_merge_base import repo, world
from .test_watch import assign, checked_out, conflicting, rows, wg_key, with_hub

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


def core(hub: Hub, pull: dict[str, Any] | None) -> None:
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


def test_a_conflict_of_the_hubs_state_is_told_with_the_keepers_files(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A conflict the hub names needs no merge of the device to confirm it: the first round reports it, on the base
    tip the hub names, and its notice carries the files the keeper's merge names (a failed session: sealed for the
    hub). The hub asks for no text: none is read."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)  # type: ignore[arg-type]
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "failed")
        tag = await assign(r, hub, sid, state_name="failed")  # type: ignore[arg-type]
        core(hub, hub_pull(github, state="conflict", base_sha=repo(github).branch("main"), text_due=False))

        async def no_read(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("the merge and the notice take the hub's tip and head: no tip, no keeper.read")

        # D2 of Review 1: neither the keeper's merge nor the notice reads a tip or the pull request's merge state
        monkeypatch.setattr(merge_base, "_tip", no_read)
        monkeypatch.setattr(keeper, "read", no_read)
        await watch.run_once(deliverer)
        report = hub.reports[-1]
        assert (report["state"], report["told_session_id"], "text" in report) == ("conflict", None, False)
        expected = prnotice.conflict_key(
            prnotice.conflict_mac_key(await wg_key(r)),
            base_sha=repo(github).branch("main"),
            head_sha=repo(github).branch("feature"),
            tag=tag,
        )
        assert report["conflict_key"] == expected
        _actor, _conflict, text = prnotice.open_notice(
            prnotice.notice_key(await wg_key(r)), wg_id=WG, epoch=1, tag=tag, task_id=TASK, sealed=report["notice"]
        )
        assert "Conflicting files (1): src/app.py" in text
        assert [row[:2] for row in await rows(r)] == [("conflict", ["src/app.py"])]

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
    """A session environment of the functions of step 2: a context, a log, no database (every read is replaced)."""

    def __init__(self) -> None:
        self.context = SimpleNamespace()
        self.lines: list[str] = []

    def log(self, text: str) -> None:
        self.lines.append(text)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield None


@dataclass
class Fakes:
    """What the round calls instead of the real reads, and what it was asked."""

    session: Any = field(default_factory=lambda: SimpleNamespace(id="s", state="idle"))
    scope: Any = "ok"
    low: bool = False
    connected: bool = True
    text: Any = "own"
    moved: bool = False
    head_repo: str | None = "Octo-Org/Hello"
    """`head.repo.full_name` of the pull request GitHub answers (None: a deleted fork)."""
    calls: list[str] = field(default_factory=list)


def faked(monkeypatch: pytest.MonkeyPatch, fakes: Fakes) -> SimpleNamespace:
    env = Env()

    async def get(_conn: Any, _sid: str) -> Any:
        return fakes.session

    async def scope(_env: Any, _link: Any) -> Any:
        if isinstance(fakes.scope, BaseException):
            raise fakes.scope
        if fakes.scope is None:
            return None
        return fakes.session, "scoped", "data", SimpleNamespace(protected_branches=[])

    @asynccontextmanager
    async def client(*_args: Any) -> AsyncIterator[Any]:
        if not fakes.connected:
            raise ops.NotConnected("no connection")
        yield SimpleNamespace(low=lambda: fakes.low)

    async def read_pull(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        fakes.calls.append("read")
        named = None if fakes.head_repo is None else {"full_name": fakes.head_repo}
        return {"head": {"ref": "feature", "sha": SHA, "repo": named}}

    async def text_round(*_args: Any, **_kwargs: Any) -> str | None:
        fakes.calls.append("text")
        if isinstance(fakes.text, BaseException):
            raise fakes.text
        return None if fakes.text is None else str(fakes.text)

    async def deliver(*_args: Any, **kwargs: Any) -> None:
        fakes.calls.append(f"deliver {kwargs['hub'].base_sha} fork={kwargs['item'].fork}")

    async def tell(*_args: Any, **kwargs: Any) -> None:
        fakes.calls.append(f"retell report={kwargs['report']}")

    async def moved(*_args: Any) -> bool:
        return fakes.moved

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(watch, "_scope", scope)
    monkeypatch.setattr(ops, "identity_client", client)
    monkeypatch.setattr(pulls, "read_pull", read_pull)
    monkeypatch.setattr(watch, "_text_round", text_round)
    monkeypatch.setattr(watch, "_deliver", deliver)
    monkeypatch.setattr(watch, "_text_tell", tell)
    monkeypatch.setattr(keeper, "moved", moved)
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


@pytest.mark.parametrize("ended", [watch.MERGED, watch.CLOSED])
@synced
async def test_an_ended_pull_request_is_reported_with_nothing_read(monkeypatch: pytest.MonkeyPatch, ended: str) -> None:
    fakes = Fakes(session=None)
    found = await round_of(faked(monkeypatch, fakes), hubbed(ended, due=True))
    assert (found.state, found.reason, fakes.calls) == (ended, None, [])


@synced
async def test_a_session_this_device_does_not_hold_is_not_opened(monkeypatch: pytest.MonkeyPatch) -> None:
    found = await round_of(faked(monkeypatch, Fakes(session=None)), hubbed())
    assert (found.state, found.reason) == (watch.CHECKING, watch.REASON_UNOPENED)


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
async def test_a_conflict_is_carried_out_on_the_hubs_tip(monkeypatch: pytest.MonkeyPatch) -> None:
    fakes = Fakes()
    deliverer = faked(monkeypatch, fakes)
    found = await round_of(deliverer, hubbed(watch.CONFLICT))
    # the reader keeps no fork: the pull request is read for it, a branch of the repository itself has none
    assert (found.state, found.fork, fakes.calls) == (watch.CONFLICT, "", ["read", f"deliver {SHA} fork="])
    # the task moved a fork pull request into the repository (`keeper.moved`): nothing to tell
    fakes.calls.clear()
    fakes.moved, fakes.head_repo = True, "someone/hello"
    found = await round_of(deliverer, hubbed(watch.CONFLICT))
    assert (found.state, found.fork, fakes.calls) == (watch.CHECKING, "someone/hello", ["read"])
    # a pull request read for its text is not read again for the fork
    fakes.calls.clear()
    fakes.moved = False
    found = await round_of(deliverer, hubbed(watch.CONFLICT, due=True))
    assert fakes.calls == ["read", "text", f"deliver {SHA} fork=someone/hello"]


@pytest.mark.parametrize(
    ("head_repo", "own", "fork"),
    [
        # a person's fork pull request the task is involved in: this device's journal names no fork of it
        ("person/hello", None, "person/hello"),
        # the task's own fork pull request after its session moved to this device: no journal entry here either
        ("taskbot/hello", None, "taskbot/hello"),
        # the task's own fork as the keeper names it: one text per prompt ID
        ("TaskBot/Hello", "taskbot/hello", "taskbot/hello"),
        (None, None, "(a deleted fork)"),
        ("octo-org/HELLO", None, ""),  # the repository itself, in another case
    ],
)
@synced
async def test_a_conflict_of_a_fork_takes_its_fork_from_the_pull_request(
    monkeypatch: pytest.MonkeyPatch, head_repo: str | None, own: str | None, fork: str
) -> None:
    """D1 of Review 1: the hub's reader names no fork, and `Memory.own_forks` holds only the pull requests this device's
    journal opened from the task's fork. The conflict takes the fork from the pull request at GitHub, as a link read
    there does, so the notice is `FORKED` (never a merge into a branch of the repository) and `keeper.moved` is
    asked; the keeper's candidate of the link keeps it in the next rounds, also those that read nothing."""
    fakes = Fakes(head_repo=head_repo)
    deliverer = faked(monkeypatch, fakes)
    kept = watch.memory(deliverer.env.context)
    if own is not None:
        kept.own_forks[link().candidate_key] = own
    asked: list[str] = []

    async def moved(_env: Any, item: keeper.Candidate, head_sha: str) -> bool:
        asked.append(f"{item.fork} {head_sha}")
        return False

    monkeypatch.setattr(keeper, "moved", moved)
    found = await round_of(deliverer, hubbed(watch.CONFLICT))
    assert (found.state, found.fork, fakes.calls) == (watch.CONFLICT, fork, ["read", f"deliver {SHA} fork={fork}"])
    assert asked == ([f"{fork} {SHA}"] if fork else [])
    # a clean round reads nothing and keeps the fork for the keeper's candidate of the link
    fakes.calls.clear()
    kept.links = [link(core=True)]
    found = await round_of(deliverer, hubbed())
    assert (found.fork, fakes.calls) == (fork, [])
    assert [item.fork for item in watch.extra(deliverer.env.context, [])] == [fork]


@pytest.mark.parametrize("state", [watch.CLEAN, watch.CONFLICT])
@synced
async def test_what_ends_a_read_ends_only_a_conflict(monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """A skip of the identity, no session record, a low quota or no connection: a conflict cannot be told and is
    `checking` with its reason (a skip goes to `_one`); every other state is reported as the hub sent it."""
    conflict = state == watch.CONFLICT
    for fakes, reason in (
        (Fakes(scope=None), watch.REASON_UNOPENED),
        (Fakes(low=True), watch.REASON_QUOTA),
        (Fakes(connected=False), watch.REASON_NOT_CONNECTED),
    ):
        found = await round_of(faked(monkeypatch, fakes), hubbed(state, due=True))
        if fakes.scope is None or conflict:  # no record of the session: whatever the state
            assert (found.state, found.reason) == (watch.CHECKING, reason)
        else:
            assert (found.state, found.reason) == (watch.CLEAN, None)
        assert fakes.calls == []
    skipped = Fakes(scope=keeper.Skip("owner_gone"))
    deliverer = faked(monkeypatch, skipped)
    if conflict:
        with pytest.raises(keeper.Skip):
            await round_of(deliverer, hubbed(state, due=True))
    else:
        assert (await round_of(deliverer, hubbed(state, due=True))).state == watch.CLEAN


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


TIP, HEAD, COMMON = "d" * 40, "e" * 40, "f" * 40


@synced
async def test_the_merge_of_a_conflict_the_hub_names_is_on_its_tip_and_head(monkeypatch: pytest.MonkeyPatch) -> None:
    """D2 of Review 1: the pull request as the hub names its conflict is its head and the base tip of the row's key,
    with only their merge base read (`compare`); no common history is no merge, as `keeper.read`."""
    hub = watch.HubPull("conflict", "feature", HEAD, "main", TIP, False, MARK)
    compared: list[tuple[str, str, str]] = []

    async def merge_base_of(_client: Any, name: str, base: str, head: str) -> str:
        compared.append((name, base, head))
        if name == "octo-org/none":
            raise CheckFailed("merge_unsupported")
        return COMMON

    monkeypatch.setattr(merge_base, "_merge_base", merge_base_of)
    client: Any = SimpleNamespace()
    assert await watch._on_hub_tip(client, "octo-org/hello", hub) == keeper.Pull("feature", HEAD, "main", TIP, COMMON)
    assert await watch._on_hub_tip(client, "octo-org/none", hub) is None
    assert compared == [("octo-org/hello", TIP, HEAD), ("octo-org/none", TIP, HEAD)]


@synced
async def test_the_files_and_the_note_of_a_conflict_the_hub_names_read_no_pull_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D2 of Review 1: `_paths` and `_notice` take the hub's tip and head (`_on_hub_tip`) and never read the pull
    request with its own tip (`keeper.read`), so the files and the note belong to the row's key."""
    hub = watch.HubPull("conflict", "feature", HEAD, "main", TIP, False, MARK)
    tips: list[str] = []

    async def on_tip(_client: Any, _repo: str, named: watch.HubPull) -> keeper.Pull:
        tips.append(str(named.base_sha))
        return keeper.Pull(named.head, named.head_sha, named.base, str(named.base_sha), str(named.base_sha))

    async def no_read(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("keeper.read")

    noted: list[keeper.Pull] = []

    async def recall(_client: Any, _item: Any, pull: keeper.Pull, _row: Any) -> str:
        noted.append(pull)
        return "note"

    async def notice_of(*args: Any, migrations: str) -> tuple[str, list[str]]:
        return f"{args[3].head_sha} {migrations}", []

    monkeypatch.setattr(watch, "_on_hub_tip", on_tip)
    monkeypatch.setattr(keeper, "read", no_read)
    monkeypatch.setattr(keeper, "recall", recall)
    monkeypatch.setattr(keeper, "notice_of", notice_of)
    env: Any = Env()
    client: Any = SimpleNamespace()
    item = keeper.Candidate("s", "Octo-Org/Hello", 1, "", TASK)
    # the head contains the hub's tip (its merge base is that tip): nothing to merge, and nothing read for it
    assert await watch._paths(env, client, item, hub=hub) is None
    row = ("conflict", HEAD, ["src/app.py"], datetime.now(UTC), None)
    text = await watch._notice(env, client, item, branch="feature", base_ref="main", base_sha=TIP, row=row, hub=hub)
    assert text == (f"{HEAD} note", [])
    assert tips == [TIP, TIP]
    assert noted == [keeper.Pull("feature", HEAD, "main", TIP, TIP)]


@synced
async def test_a_conflict_the_hub_names_is_told_unnamed_at_once_when_the_merge_finds_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D1 of Review 2: the hub's conflict needs no confirmation by the keeper's merge (GB-45) - a merge that finds none
    answers `UNNAMED` in the first round, records no round of disagreement (`_unconfirmed`) and reads no pull request;
    a merge that names files answers them. Without the hub the first disagreement is still `None` (a link read at
    GitHub, whose `mergeable` may belong to an older base)."""
    hub = watch.HubPull("conflict", "feature", HEAD, "main", TIP, False, MARK)
    conflicts: list[str] = []

    async def on_tip(_client: Any, _repo: str, named: watch.HubPull) -> keeper.Pull:
        return keeper.Pull(named.head, named.head_sha, named.base, str(named.base_sha), COMMON)

    async def no_read(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("keeper.read")

    async def tree_files(*_args: Any) -> dict[str, str]:
        return {}

    async def run(*_args: Any) -> str:
        return "scratch"

    async def compute(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(conflicts=set(conflicts))

    monkeypatch.setattr(watch, "_on_hub_tip", on_tip)
    monkeypatch.setattr(keeper, "read", no_read)
    monkeypatch.setattr(merge_base, "tree_files", tree_files)
    monkeypatch.setattr(bulkio, "run", run)
    monkeypatch.setattr(keeper, "compute", compute)
    env: Any = Env()
    client: Any = SimpleNamespace()
    item = keeper.Candidate("s", "Octo-Org/Hello", 1, "", TASK)
    assert await watch._paths(env, client, item, hub=hub) == [watch.UNNAMED]
    assert await watch._paths(env, client, item, hub=hub) == [watch.UNNAMED]  # every round, never `None`
    assert watch._unconfirmed(env.context) == {}
    conflicts.extend(["src/b.py", "src/a.py"])
    assert await watch._paths(env, client, item, hub=hub) == ["src/a.py", "src/b.py"]
    # a link read at GitHub: the first disagreement tells nothing yet, the second one tells it
    conflicts.clear()
    read = keeper.Pull("feature", HEAD, "main", TIP, COMMON)

    async def read_at_github(*_args: Any, **_kwargs: Any) -> keeper.Pull:
        return read

    monkeypatch.setattr(keeper, "read", read_at_github)
    assert await watch._paths(env, client, item) is None
    assert await watch._paths(env, client, item) == [watch.UNNAMED]
