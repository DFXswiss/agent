"""U-RUN-github (HOT-33 addendum of 2026-12-31): a task's branch lies in the repository itself whenever the hub names an
account that writes it (`agent_runner.github.branch_home`), through the operation pipeline against the GitHub double.

The world: the task owner's own account signs but may only read the repository; the organization's GitHub App, enabled
for the workgroup, may write it, and the hub names it (`WriterHub`, the double of
`GET /v1/device/core-writer/{owner}/{name}`). Nobody names an identity. Branch, commit, push and pull request go to the
repository with the App, whether or not the own account has a fork or could make one. Without an account the way through
the fork is as before and says what will not run (`fork.notice`). A branch the task made in its fork stays there."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

from agent_runner.credentials import cache, identities
from agent_runner.github import branch_home, fork, identity
from agent_runner.github.branch_home import ISSUE_TYPE, PULL_TYPE, UPDATE_TYPE
from agent_runner.github.client import GitHubError
from agent_runner.operations import records
from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import store_scope_key
from agent_runner.subagents import guest_features
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..credentials.identity_kit import ORG_A, choose, identity_body
from ..credentials.kit import ALICE, ck
from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, refused, run10, user_signing_key
from .test_app_pipeline import BOT, LISTED, Kit
from .test_fork import FORK, README, SUMMARY, advance, checked_out, ok, reader_world, refs, writes
from .test_fork import READER as TOKEN
from .test_merge_identity import acted, forked_world, message
from .test_merge_identity import started as started_kit

WORK = "refs/heads/work"
CREATE = {"repo": REPO, "branch": "work", "from": "main"}
PULL = {"repo": REPO, "head": "work", "base": "main", "title": "Change", "body": SUMMARY}
BRANCH_TYPE, COMMIT_TYPE, PUSH_TYPE = "github.create_branch", "github.commit", "github.push"
CORE_WRITER = f"/v1/device/core-writer/{REPO}"
READER_LOGIN = FORK.partition("/")[0]


@dataclass
class WriterHub:
    """The hub's answer to which account writes the repository, by the rules of `agent_hub.pulls.device_writer` as far
    as the device sees them; every request and answer is checked against the contract."""

    hub: Any
    writer: str | None
    refusal: tuple[int, dict[str, Any]] | None = None
    raw: dict[str, Any] | None = None
    """An answer sent without the contract check (a hub that breaks the contract)."""
    asked: list[dict[str, str]] = field(default_factory=list)
    installed: bool = True
    """The hub keeps that the App's installation reaches the repository."""
    pulled: bool = False
    """The hub keeps an open pull request of the acting account with the branch, not where it comes from."""
    operations: list[dict[str, Any]] | None = field(default_factory=list)
    """The task's operations as the hub registered them, None where it cannot answer (`results.branch_fork`)."""

    def install(self) -> WriterHub:
        original = self.hub.route

        def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
            split = urlsplit(target)
            if (method, split.path) == ("GET", CORE_WRITER):
                return self.answer(dict(parse_qsl(split.query)))
            if (method, split.path) == ("GET", f"/v1/device/tasks/{TASK}"):
                if self.operations is None:
                    return 503, {"error": "unavailable"}
                return 200, {"task": {"task_id": TASK}, "sessions": [], "operations": self.operations}
            answer: tuple[int, dict[str, Any]] = original(method, target, body)
            return answer

        self.hub.route = route
        return self

    def answer(self, query: dict[str, str]) -> tuple[int, dict[str, Any]]:
        self.hub.check("api/device-core-writer.request.json", query)
        self.asked.append({name: value for name, value in query.items() if name not in ("session", "login")})
        assert query.get("login") == (READER_LOGIN if "branch" in query else None)
        if self.refusal is not None:
            return self.refusal
        if self.raw is not None:
            return 200, self.raw
        reason = self.reason(query)
        if reason is None:
            answer: dict[str, Any] = {"writer": {"identity": self.writer, "login": BOT, "installed": self.installed}}
        else:
            answer = {"writer": None, "reason": reason}
        self.hub.check("api/device-core-writer.response.json", answer)
        return 200, answer

    def reason(self, query: dict[str, str]) -> str | None:
        if query["act"] == "change":
            return None if self.writer is not None and query.get("opened") == self.writer else "author"
        if "fork" in query:
            return "fork"
        if query["act"] == "pull" and "chosen" in query:
            return "chosen"
        if self.writer is None or query.get("passed") == self.writer:
            return "no_writer"
        looks = query["act"] == "pull" or (self.pulled and "branch" in query)
        return "unknown" if looks and "here" not in query else None


async def started(r: R10) -> tuple[Kit, str, str, WriterHub]:
    """`test_merge_identity.started` with a hub that names the App."""
    kit, company, sid = await started_kit(r)
    return kit, company, sid, WriterHub(kit.env.hub, company).install()


async def committed(r: R10, sid: str, text: str) -> Any:
    root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
    if not root.exists():
        await checked_out(r, sid)
    (root / README).write_text(text)
    return await r.run(sid, COMMIT_TYPE, {"repo": REPO, "branch": "work", "message": "Change."})


async def pushed(r: R10, sid: str, sha: str) -> Any:
    return await r.run(sid, PUSH_TYPE, {"repo": REPO, "branch": "work", "commit_sha": sha})


@pytest.mark.parametrize("case", ["a fork exists", "a fork could be made", "no fork possible"])
def test_every_step_goes_to_the_repository_with_the_app(
    store_dsn: str, start_github: Any, tmp_path: Path, case: str
) -> None:
    world = forked_world(fork_exists=case == "a fork exists", allow=case != "no fork possible")
    github = start_github(world=world)
    forks = refs(github, FORK)

    async def body(r: R10) -> None:
        _kit, company, sid, hub = await started(r)
        made = await r.run(sid, BRANCH_TYPE, CREATE)
        assert ok(made, BRANCH_TYPE) == {"branch": "work", "sha": refs(github, REPO)["refs/heads/main"]}
        commit = await committed(r, sid, "changed\n")
        sha = ok(commit, COMMIT_TYPE)["commit_sha"]
        push = await pushed(r, sid, sha)
        assert refs(github, REPO)[WORK] == sha
        pull = await r.run(sid, PULL_TYPE, PULL)
        for op, op_type in ((commit, COMMIT_TYPE), (push, PUSH_TYPE), (pull, PULL_TYPE)):
            assert not {"fork", "fork_notice"} & ok(op, op_type).keys()
        assert {acted(op) for op in (made, commit, push, pull)} == {company}
        assert hub.asked == [
            {"act": "branch"},
            {"act": "branch", "branch": "work", "here": "1"},
            {"act": "branch", "branch": "work", "here": "1"},
            {"act": "pull", "branch": "work", "here": "1"},
        ]
        assert refs(github, FORK) == forks
        # where the branch goes costs no read of a fork (E-93)
        assert not [path for path in github.paths() if FORK in path or "forks" in path or "/user/repos" in path]

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize("answers", ["no account", "a hub of before the route"])
def test_without_an_account_that_may_write_the_fork_is_used_and_says_what_will_not_run(
    store_dsn: str, start_github: Any, tmp_path: Path, answers: str
) -> None:
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        _kit, _company, sid, hub = await started(r)
        hub.writer = None
        if answers == "a hub of before the route":
            hub.refusal = (404, {"error": "not_found"})
        made = ok(await r.run(sid, BRANCH_TYPE, CREATE), BRANCH_TYPE)
        assert {name: made[name] for name in ("fork", "fork_notice")} == fork.notice(REPO, FORK)
        assert "starts no light checks" in made["fork_notice"]
        assert "What helps:" in made["fork_notice"]
        sha = ok(await committed(r, sid, "changed\n"), COMMIT_TYPE)["commit_sha"]
        assert ok(await pushed(r, sid, sha), PUSH_TYPE)["fork"] == FORK
        assert WORK not in refs(github, REPO)
        pull = ok(await r.run(sid, PULL_TYPE, PULL), PULL_TYPE)
        assert pull["fork_notice"] == made["fork_notice"]
        assert [asked.get("fork") for asked in hub.asked] == [None, "1", "1", "1"]

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


INSTALLATION = "GET /repos/{owner}/{repo}/installation"
PASSES = ["not installed", "not released to the workgroup", "no App"]


@pytest.mark.parametrize("case", ["it writes", *PASSES])
def test_the_device_looks_whether_an_app_the_hub_knows_no_installation_of_writes(
    store_dsn: str, start_github: Any, tmp_path: Path, case: str
) -> None:
    """A repository outside the coordinated ones: an App that may write it is used as everywhere, and one that may not
    is passed over, so the way through the fork stays what it was and says what will not run."""
    world = forked_world()
    if case == "not installed":
        world["installations"].pop()
    github = start_github(world=world)

    async def body(r: R10) -> None:
        kit, company, sid, hub = await started(r)
        hub.installed = False
        if case == "not released to the workgroup":
            await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)
        elif case == "no App":
            hub.writer = kit.hub.add(identity_body(token=""), owner=ORG_A, kind="org")
            await choose(kit.env.pool, enabled=[(hub.writer, WG)], session_id=sid, task_id=TASK)
        op = await r.run(sid, BRANCH_TYPE, CREATE)
        made = ok(op, BRANCH_TYPE)
        if case == "it writes":
            assert (acted(op), hub.asked) == (company, [{"act": "branch"}])
            assert "fork" not in made
            assert WORK in refs(github, REPO)
        else:
            assert hub.asked == [{"act": "branch"}, {"act": "branch", "passed": hub.writer}]
            assert {name: made[name] for name in ("fork", "fork_notice")} == fork.notice(REPO, FORK)
            assert acted(op) != company

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize("case", ["the repository is not selected", "it may open no pull request"])
def test_an_installation_of_the_owner_that_does_not_carry_the_operation_is_passed_over(
    store_dsn: str, start_github: Any, tmp_path: Path, case: str
) -> None:
    """The record names an installation of the repository's owner that may write contents. That says neither that the
    repository is among the selected ones nor that the App may do what the operation writes: the next App is asked for
    before a token is refused."""
    world = forked_world()
    installation = world["installations"][-1]
    if case == "the repository is not selected":
        installation["repositories"] = ["octo-org/second"]
    else:
        installation["permissions"] = {"metadata": "read", "contents": "write", "pull_requests": "read"}
    github = start_github(world=world)
    advance(github, REPO, "topic", {"later.txt": "later\n"})

    async def body(r: R10) -> None:
        kit, company, sid, hub = await started(r)
        hub.installed = False
        hub.writer = await kit.company(installations=LISTED)
        await choose(kit.env.pool, enabled=[(company, WG), (hub.writer, WG)], session_id=sid, task_id=TASK)
        op = await r.run(sid, PULL_TYPE, {**PULL, "head": "topic"})
        assert ok(op, PULL_TYPE)["fork"] == FORK  # no App is left: the acting account's own way
        assert acted(op) not in (company, hub.writer)
        assert hub.asked[-1] == {"act": "pull", "branch": "topic", "here": "1", "passed": hub.writer}

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize("route", ["GET /app", INSTALLATION])
def test_a_look_github_does_not_answer_now_holds_the_operation(
    store_dsn: str, start_github: Any, tmp_path: Path, route: str
) -> None:
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        _kit, _company, sid, hub = await started(r)
        hub.installed = False
        github.faults({"route": route, "kind": "error", "status": 502, "times": 5})
        op = await r.run(sid, BRANCH_TYPE, CREATE)
        assert (op.state, op.held_reason, op.answer) == ("received", "github_unavailable", None)
        assert writes(github) == []

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize("case", ["another App's key", "GitHub refuses to show the installation"])
def test_an_app_that_github_does_not_take_is_passed_over(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    checks = identity.check_account

    async def other_app(context: Any, operation: Any, data: Any, version: int) -> None:
        if data["identity_kind"] == identities.ORG:
            raise CheckFailed("identity_unavailable", message=identity.OTHER_APP)
        await checks(context, operation, data, version)

    async def forbidden(_context: Any, _app: Any, _operation: Any, _repo: str) -> bool:
        raise GitHubError("forbidden", status=403)

    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        _kit, _company, sid, hub = await started(r)
        hub.installed = False
        if case == "another App's key":
            monkeypatch.setattr(identity, "check_account", other_app)
        else:
            monkeypatch.setattr(identity, "app_operates", forbidden)
        assert ok(await r.run(sid, BRANCH_TYPE, CREATE), BRANCH_TYPE)["fork"] == FORK

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_an_app_to_look_at_whose_key_is_on_its_way_holds_the_operation(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, _company, sid, hub = await started(r)
        hub.installed = False
        await without_key(kit, monkeypatch)
        op = await r.run(sid, BRANCH_TYPE, CREATE)
        assert (op.state, op.held_reason) == ("received", "github_connection")

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_a_hub_that_names_a_passed_record_again_breaks_the_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never(_request: Any, _writer: Any, _repo: str) -> bool:
        return False

    monkeypatch.setattr(identity, "writes", never)
    hub = Answers({"writer": {**NAMED["writer"], "installed": False}})
    with pytest.raises(CheckFailed) as refusal:
        with_hub(monkeypatch, hub, BRANCH_TYPE, {}, created)
    assert (refusal.value.code, refusal.value.message) == ("upstream_error", branch_home.BROKEN)
    assert len(hub.targets) == 2


def test_an_account_chosen_for_the_task_is_not_replaced_and_the_refusal_names_the_writer(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, company, sid, hub = await started(r)
        reader = kit.hub.add(identity_body(token=TOKEN, signing_key=user_signing_key()), owner=ALICE)
        await choose(kit.env.pool, enabled=[(company, WG)], task_choice=reader, session_id=sid, task_id=TASK)
        op = await r.run(sid, BRANCH_TYPE, CREATE)
        assert refused(op) == "repo_read_only"
        assert "the platform starts no light checks for a pull request from a fork" in message(op)
        assert message(op).endswith(identity.USE_WRITER.format(identity=company, login=BOT))
        assert hub.asked == [{"act": "branch", "chosen": "1"}]
        assert writes(github) == []
        named = await r.run(sid, BRANCH_TYPE, {**CREATE, "github_identity": company})
        assert "fork" not in ok(named, BRANCH_TYPE)
        assert WORK in refs(github, REPO)
        assert len(hub.asked) == 1  # an App that writes the repository asks nothing

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize("missing", ["the hub's answer", "the result of a push"])
def test_a_branch_whose_place_cannot_be_read_is_written_nowhere(
    store_dsn: str, start_github: Any, tmp_path: Path, missing: str
) -> None:
    """The session moved here from another device that wrote the branch: without that device's result nobody knows
    whether the branch is in the fork. Where an account writes the repository the operation is refused and names the
    way out; where none does, the place changes nothing."""
    github = start_github(world=forked_world())
    world = github.double.world
    for owner, name in (tuple(FORK.split("/")), ("octo-org", "hello")):
        there = world.repo(owner, name)
        assert there is not None
        there.refs[WORK] = there.refs["refs/heads/main"]
        advance(github, f"{owner}/{name}", "work", {"later.txt": "later\n"})
    push = {"id": RECORD, "type": PUSH_TYPE, "state": "succeeded", "error_code": None, "result_event_id": RECORD}

    async def body(r: R10) -> None:
        _kit, company, sid, hub = await started(r)
        hub.operations = None if missing == "the hub's answer" else [push]
        op = await committed(r, sid, "changed\n")
        assert (refused(op), message(op)) == ("upstream_error", branch_home.UNPLACED.format(identity=company))
        assert hub.asked == [{"act": "branch", "branch": "work"}]
        assert writes(github) == []
        named = {"repo": REPO, "branch": "work", "message": "Change.", "github_identity": company}
        assert "fork" not in ok(await r.run(sid, COMMIT_TYPE, named), COMMIT_TYPE)
        hub.writer = None
        assert ok(await r.run(sid, PULL_TYPE, PULL), PULL_TYPE)

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize("both", [False, True], ids=["only in the fork", "in both, the fork's tip is the task's"])
def test_a_branch_the_task_has_in_its_fork_stays_there(
    store_dsn: str, start_github: Any, tmp_path: Path, both: bool
) -> None:
    """The hub names an account only after the task made its branch in the fork: its commits and its pull request go on
    there, so nothing of the task is split over two branches. A new branch goes to the repository."""
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        _kit, company, sid, hub = await started(r)
        hub.writer = None
        ok(await r.run(sid, BRANCH_TYPE, CREATE), BRANCH_TYPE)
        first = ok(await committed(r, sid, "first\n"), COMMIT_TYPE)["commit_sha"]
        hub.writer = company
        # the commit of the fork is pushed there, whatever the repository holds
        assert ok(await pushed(r, sid, first), PUSH_TYPE)["fork"] == FORK
        if both:
            there = github.double.world.repo("octo-org", "hello")
            assert there is not None
            there.refs[WORK] = there.refs["refs/heads/main"]
        second = ok(await committed(r, sid, "second\n"), COMMIT_TYPE)
        assert (second["parent_sha"], second["fork"]) == (first, FORK)
        assert ok(await pushed(r, sid, second["commit_sha"]), PUSH_TYPE)["fork"] == FORK
        assert ok(await r.run(sid, PULL_TYPE, PULL), PULL_TYPE)["fork"] == FORK
        other = await r.run(sid, BRANCH_TYPE, {**CREATE, "branch": "other"})
        assert "fork" not in ok(other, BRANCH_TYPE)
        assert acted(other) == company

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_a_branch_the_fork_only_copied_is_the_repositorys(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """A fork holds copies of the repository's branches: a branch a person pushed into the repository is found there,
    whatever the fork holds."""
    github = start_github(world=forked_world())
    advance(github, REPO, "topic", {"later.txt": "later\n"})
    assert "refs/heads/topic" in refs(github, FORK)

    async def body(r: R10) -> None:
        _kit, company, sid, hub = await started(r)
        op = await r.run(sid, PULL_TYPE, {**PULL, "head": "topic"})
        assert "fork" not in ok(op, PULL_TYPE)
        assert acted(op) == company
        asked = {"act": "pull", "branch": "topic"}
        assert hub.asked == [asked, {**asked, "here": "1"}]

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_a_branch_only_the_fork_holds_opens_its_pull_request_from_there(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """A person, or another task, pushed it into the fork: the task made nothing there and the hub knows nothing of it.
    The pull request is opened from the fork as before, and the answer says what will not run for it."""
    github = start_github(world=forked_world())
    advance(github, REPO, "topic", {"later.txt": "later\n"})
    there = github.double.world.repo("octo-org", "hello")
    assert there is not None
    del there.refs["refs/heads/topic"]

    async def body(r: R10) -> None:
        _kit, company, sid, hub = await started(r)
        op = await r.run(sid, PULL_TYPE, {**PULL, "head": "topic"})
        made = ok(op, PULL_TYPE)
        assert {name: made[name] for name in ("fork", "fork_notice")} == fork.notice(REPO, FORK)
        assert acted(op) != company
        assert hub.asked == [{"act": "pull", "branch": "topic"}]

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize("both", [False, True], ids=["only in the fork", "in the repository as well"])
def test_a_commit_to_the_branch_of_an_open_pull_request_looks_where_the_branch_is(
    store_dsn: str, start_github: Any, tmp_path: Path, both: bool
) -> None:
    """A later task goes on with an open pull request of the acting account outside the core repositories: its commits
    reach the branch of the fork, and no second branch of that name is made in the repository."""
    github = start_github(world=forked_world())
    world = github.double.world
    names = [tuple(FORK.split("/")), ("octo-org", "hello")]
    for owner, name in names if both else names[:1]:
        found = world.repo(owner, name)
        assert found is not None
        found.refs[WORK] = found.refs["refs/heads/main"]

    async def body(r: R10) -> None:
        _kit, company, sid, hub = await started(r)
        hub.pulled = True
        commit = await committed(r, sid, "more\n")
        made = ok(commit, COMMIT_TYPE)
        push = ok(await pushed(r, sid, made["commit_sha"]), PUSH_TYPE)
        assert made.get("fork") == push.get("fork") == (None if both else FORK)
        assert (acted(commit) == company) is both
        assert (WORK in refs(github, REPO)) is both
        assert refs(github, REPO if both else FORK)[WORK] == made["commit_sha"]

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_a_failure_of_the_moment_holds_the_operation_and_never_sends_it_to_the_fork(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """GitHub does not answer the account check of the App the hub named: that is no answer. The operation waits, and
    once GitHub answers again it goes to the repository."""
    github = start_github(world=forked_world())
    forks = refs(github, FORK)

    async def body(r: R10) -> None:
        _kit, company, sid, _hub = await started(r)
        github.faults({"route": "GET /app", "kind": "error", "status": 502})
        held = await r.run(sid, BRANCH_TYPE, CREATE)
        assert (held.state, held.held_reason, held.answer) == ("received", "github_unavailable", None)
        assert writes(github) == []
        pipeline = r.ok.pipeline
        reason, _next_check, _session = pipeline._quota_until[held.id]
        pipeline._quota_until[held.id] = (reason, 0.0, sid)  # the time of the next check has come
        await pipeline.process(held.id)
        op = await r.ok.op(held.id)
        assert op.state == "succeeded", op.answer
        assert op.result == {"branch": "work", "sha": refs(github, REPO)["refs/heads/main"]}
        assert acted(op) == company
        assert refs(github, FORK) == forks

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize(
    ("status", "code", "text"),
    [
        (503, "unavailable", branch_home.UNREACHABLE),
        (429, "rate_limited", branch_home.UNREACHABLE),
        (403, "forbidden", branch_home.REFUSED.format(code="forbidden")),
    ],
)
def test_a_hub_that_names_nobody_now_never_sends_a_branch_to_the_fork(  # noqa: PLR0917 - the cases
    store_dsn: str, start_github: Any, tmp_path: Path, status: int, code: str, text: str
) -> None:
    github = start_github(world=forked_world())
    forks = refs(github, FORK)

    async def body(r: R10) -> None:
        _kit, company, sid, hub = await started(r)
        hub.refusal = (status, {"error": code})
        op = await r.run(sid, BRANCH_TYPE, CREATE)
        assert (refused(op), message(op)) == ("upstream_error", text)
        assert writes(github) == []
        hub.refusal = None
        again = await r.run(sid, BRANCH_TYPE, CREATE)
        assert "fork" not in ok(again, BRANCH_TYPE)
        assert acted(again) == company
        assert refs(github, FORK) == forks

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize(
    ("status", "code", "refusal"),
    [
        (503, "unavailable", "upstream_error"),
        (429, "rate_limited", "upstream_error"),
        (403, "forbidden", "repo_read_only"),
        (404, "not_found", "repo_read_only"),
    ],
)
def test_a_named_record_the_hub_does_not_give_refuses_the_operation(  # noqa: PLR0917 - the cases
    store_dsn: str, start_github: Any, tmp_path: Path, status: int, code: str, refusal: str
) -> None:
    """Never the fork, and never another account in its place."""
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, company, sid, _hub = await started(r)
        kit.hub.refusals[company] = (status, {"error": code})
        op = await r.run(sid, BRANCH_TYPE, CREATE)
        assert refused(op) == refusal
        if refusal == "upstream_error":
            assert message(op) == identity.HUB_FAILED
        else:
            assert message(op).endswith(identity.NO_WRITER)
        assert writes(github) == []

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_a_named_record_this_device_may_not_use_refuses_the_operation(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The device keeps its own check of the record: the workgroup's release ended since the hub read it, or the
    record holds no App."""
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, company, sid, hub = await started(r)
        await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)
        op = await r.run(sid, BRANCH_TYPE, CREATE)
        assert refused(op) == "repo_read_only"
        assert message(op).endswith(identity.NO_WRITER)
        hub.writer = kit.hub.add(identity_body(token=""), owner=ORG_A, kind="org")
        await choose(kit.env.pool, enabled=[(company, WG), (hub.writer, WG)], session_id=sid, task_id=TASK)
        op = await r.run(sid, BRANCH_TYPE, CREATE)
        assert refused(op) == "repo_read_only"
        assert writes(github) == []

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


async def without_key(kit: Any, monkeypatch: pytest.MonkeyPatch, *, comes: bool = True) -> None:
    """This device does not hold the credential key of the organization's records, and gets it later or never."""
    async with kit.env.pool.connection() as conn:
        await conn.execute("DELETE FROM runner.scope_key WHERE scope = 'cred' AND scope_id = %s", (ORG_A,))
    eligible = cache.eligible
    monkeypatch.setattr(cache, "eligible", lambda context, owner: comes if owner == ORG_A else eligible(context, owner))


@pytest.mark.parametrize("cached", [True, False], ids=["the record is cached", "the record is not cached yet"])
@pytest.mark.parametrize("comes", [True, False], ids=["the key is on its way", "the key never comes here"])
def test_a_writer_whose_key_is_on_its_way_holds_the_operation(  # noqa: PLR0917 - the cases
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comes: bool, cached: bool
) -> None:
    """The operation goes on once the key arrives, also when its first check found the record on this device and so
    changed nothing else the pipeline remembers (`identities.generation`). A key that never comes to this device
    refuses the operation visibly; it does not go to the fork."""
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, company, sid, _hub = await started(r)
        if cached:
            await identities.sync_owner(kit.env.context, ORG_A)
        await without_key(kit, monkeypatch, comes=comes)
        op = await r.run(sid, BRANCH_TYPE, CREATE)
        if comes:
            assert (op.state, op.held_reason) == ("received", "github_connection")
            await r.ok.pipeline.process(op.id)
            assert (await r.ok.op(op.id)).state == "received"
            assert writes(github) == []
            async with session(kit.env.pool) as conn:
                await store_scope_key(conn, kit.env.sync.storage_key, ("cred", ORG_A, 1), ck(ORG_A, 1), source="wrap")
            await r.ok.pipeline.process(op.id)
            op = await r.ok.op(op.id)
            assert op.state == "succeeded", op.answer
            assert "fork" not in (op.result or {})
            assert acted(op) == company
        else:
            assert refused(op) == "repo_read_only"
            assert message(op).endswith(identity.NO_WRITER)
            assert writes(github) == []

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_a_branch_in_the_fork_goes_on_while_the_writers_key_is_on_its_way(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No writer changes where the branch of the fork goes, so its steps do not wait for one; a new branch does."""
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, company, sid, hub = await started(r)
        hub.writer = None
        ok(await r.run(sid, BRANCH_TYPE, CREATE), BRANCH_TYPE)
        hub.writer = company
        await without_key(kit, monkeypatch)
        commit = ok(await committed(r, sid, "first\n"), COMMIT_TYPE)
        assert commit["fork"] == FORK
        assert ok(await pushed(r, sid, commit["commit_sha"]), PUSH_TYPE)["fork"] == FORK
        assert ok(await r.run(sid, PULL_TYPE, PULL), PULL_TYPE)["fork"] == FORK
        other = await r.run(sid, BRANCH_TYPE, {**CREATE, "branch": "other"})
        assert (other.state, other.held_reason) == ("received", "github_connection")

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_a_chosen_account_opens_the_pull_request_of_the_repositorys_branch_as_before(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The branch is in the repository and not in the fork: no fork is involved, so the chosen account that may only
    read the repository is not refused for the one that writes it."""
    github = start_github(world=forked_world())
    head = advance(github, REPO, "topic", {"later.txt": "later\n"})
    there = github.double.world.repo("octo-user", FORK.partition("/")[2])
    assert there is not None
    del there.refs["refs/heads/topic"]

    async def body(r: R10) -> None:
        kit, company, sid, hub = await started(r)
        reader = kit.hub.add(identity_body(token=TOKEN, signing_key=user_signing_key()), owner=ALICE)
        await choose(kit.env.pool, enabled=[(company, WG)], task_choice=reader, session_id=sid, task_id=TASK)
        op = await r.run(sid, PULL_TYPE, {**PULL, "head": "topic"})
        assert "fork" not in ok(op, PULL_TYPE)
        assert acted(op) == reader
        assert hub.asked == [{"act": "pull", "branch": "topic", "chosen": "1"}]
        assert refs(github, REPO)["refs/heads/topic"] == head

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_the_app_changes_and_only_it_the_pull_request_it_opened(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """GitHub refuses the text of a pull request to an account that neither opened it nor writes the repository: the
    task goes on with the App that opened it, and an account chosen for the task is told so. The own pull request from
    the fork stays with the own account."""
    github = start_github(world=forked_world())
    advance(github, REPO, "topic", {"later.txt": "later\n"})

    async def body(r: R10) -> None:
        kit, company, sid, hub = await started(r)
        opened = ok(await r.run(sid, PULL_TYPE, {**PULL, "head": "topic"}), PULL_TYPE)["number"]
        change = {"repo": REPO, "number": opened, "title": "Another title"}
        op = await r.run(sid, UPDATE_TYPE, change)
        assert ok(op, UPDATE_TYPE)["title"] == "Another title"
        assert acted(op) == company
        assert hub.asked[-1] == {"act": "change", "number": str(opened), "opened": company}

        hub.writer = None
        ok(await r.run(sid, BRANCH_TYPE, CREATE), BRANCH_TYPE)
        sha = ok(await committed(r, sid, "mine\n"), COMMIT_TYPE)["commit_sha"]
        ok(await pushed(r, sid, sha), PUSH_TYPE)
        own = await r.run(sid, PULL_TYPE, PULL)
        made = ok(own, PULL_TYPE)
        assert made["fork"] == FORK
        hub.writer = company
        op = await r.run(sid, UPDATE_TYPE, {**change, "number": made["number"]})
        assert ok(op, UPDATE_TYPE)["title"] == "Another title"
        assert acted(op) == acted(own) != company

        reader = kit.hub.add(identity_body(token=TOKEN, signing_key=user_signing_key()), owner=ALICE)
        await choose(kit.env.pool, enabled=[(company, WG)], task_choice=reader, session_id=sid, task_id=TASK)
        op = await r.run(sid, UPDATE_TYPE, {**change, "title": "A third title"})
        assert refused(op) == "repo_read_only"
        assert f"{BOT} opened pull request #{opened}" in message(op)
        assert message(op).endswith(identity.USE_WRITER.format(identity=company, login=BOT))

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


READS: dict[str, Any] = {"permissions": {"pull": True, "triage": False, "push": False}}
TRIAGES: dict[str, Any] = {"permissions": {"pull": True, "triage": True, "push": False}}
WRITES: dict[str, Any] = {"permissions": {"pull": True, "triage": True, "push": True}}
RECORD = "01930006-0000-7000-8000-0000000000a1"
NAMED = {"writer": {"identity": RECORD, "login": BOT, "installed": True}}
NOBODY = {"writer": None, "reason": "author"}


@pytest.mark.parametrize(
    ("op_type", "params", "rights", "asks"),
    [
        (UPDATE_TYPE, {"body": "Text."}, READS, True),
        (UPDATE_TYPE, {"title": "Title"}, TRIAGES, True),
        (UPDATE_TYPE, {"draft": True}, READS, True),
        (UPDATE_TYPE, {"draft": False}, READS, False),
        (UPDATE_TYPE, {"labels": []}, READS, False),
        (UPDATE_TYPE, {"body": "Text."}, WRITES, False),
        (ISSUE_TYPE, {"state": "closed"}, READS, True),
        (ISSUE_TYPE, {"state": "closed"}, {}, False),
        (ISSUE_TYPE, {"state": "closed"}, TRIAGES, False),
        (ISSUE_TYPE, {"title": "Title"}, READS, False),
    ],
    ids=[
        "text",
        "title with triage",
        "back to a draft",
        "ready is the hub's",
        "labels",
        "the account writes itself",
        "closing",
        "closing with unknown rights",
        "closing with triage",
        "no state",
    ],
)
def test_which_change_of_a_pull_request_asks_for_its_opener(
    monkeypatch: pytest.MonkeyPatch, op_type: str, params: dict[str, Any], rights: dict[str, Any], asks: bool
) -> None:
    hub = Answers(NAMED)

    def change() -> None:
        with_hub(monkeypatch, hub, op_type, params, lambda request, client: changed(request, client, rights))

    if asks:
        with pytest.raises(identity.WriterNeeded) as raised:
            change()
        assert f"{BOT} opened pull request #7" in raised.value.cause
        assert raised.value.writer == identity.Writer(RECORD, BOT)
        hub.body = NOBODY  # another account opened it: the acting account goes on, and GitHub's answer counts
        change()
        assert len(hub.targets) == 2
    else:
        change()
        assert hub.targets == []


@dataclass
class Answers:
    """The hub's client with one answer, or failure, to every request."""

    body: Any
    targets: list[str] = field(default_factory=list)

    async def request(self, method: str, target: str) -> Any:
        assert method == "GET"
        self.targets.append(target)
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


@asynccontextmanager
async def no_store(_pool: Any) -> AsyncIterator[None]:
    yield None


async def no_opener(_conn: Any, _task: str, _repo: str, _number: int) -> None:
    """The task opened no pull request on this device."""


def with_hub(
    monkeypatch: pytest.MonkeyPatch,
    hub: Answers,
    op_type: str,
    params: dict[str, Any],
    call: Callable[[Any, Any], Awaitable[None]],
) -> None:
    monkeypatch.setattr(identity, "current", lambda: SimpleNamespace(chosen=False))
    monkeypatch.setattr(branch_home, "runtime", lambda _context: SimpleNamespace(client=hub))
    monkeypatch.setattr(branch_home, "store_session", no_store)
    monkeypatch.setattr(records, "pull_opener", no_opener)
    client = SimpleNamespace(company_app=None, web_url="https://github.example")
    request = SimpleNamespace(
        operation=SimpleNamespace(type=op_type),
        params={"number": 7, **params},
        session=SimpleNamespace(id=RECORD, task_id=TASK),
        context=SimpleNamespace(pool=None),
    )

    async def run() -> None:
        await call(request, client)

    asyncio.run(run())


async def changed(request: Any, client: Any, rights: dict[str, Any]) -> None:
    await branch_home.changes_here(request, client, REPO, rights)


async def created(request: Any, client: Any) -> None:
    await branch_home.writes_here(request, client, REPO, READS)


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        (HubTransportError("hub_unreachable"), branch_home.UNREACHABLE),
        (HubRefusal(500, "internal"), branch_home.UNREACHABLE),
        (HubRefusal(400, "request_invalid"), branch_home.REFUSED.format(code="request_invalid")),
        ({}, branch_home.BROKEN),
        ({"writer": None, "reason": "later"}, branch_home.BROKEN),
        ({"writer": "x"}, branch_home.BROKEN),
        ({"writer": {"identity": "x", "login": BOT, "installed": True}}, branch_home.BROKEN),
        ({"writer": {"identity": RECORD, "login": "octo-user", "installed": True}}, branch_home.BROKEN),
        ({"writer": {"identity": RECORD, "installed": True}}, branch_home.BROKEN),
        ({"writer": {"identity": RECORD, "login": BOT}}, branch_home.BROKEN),
    ],
)
def test_an_answer_that_is_none_is_no_account_and_no_fork(
    monkeypatch: pytest.MonkeyPatch, answer: Any, text: str
) -> None:
    with pytest.raises(CheckFailed) as refusal:
        with_hub(monkeypatch, Answers(answer), BRANCH_TYPE, {}, created)
    assert (refusal.value.code, refusal.value.message) == ("upstream_error", text)


def test_a_guest_before_the_change_gets_the_results_without_the_notice() -> None:
    result = {"branch": "work", "sha": "a" * 40, **fork.notice(REPO, FORK)}
    answer = {"operation_id": "x", "status": "succeeded", "result": result}
    older = guest_features.without_fork_notice(answer)
    assert older == {**answer, "result": {"branch": "work", "sha": "a" * 40, "fork": FORK}}
    assert guest_features.without_fork_notice({"status": "pending"}) == {"status": "pending"}


def test_the_notice_fits_its_bound_for_the_longest_names() -> None:
    longest = "o" * 39 + "/" + "r" * 100
    text = fork.notice(longest, longest)["fork_notice"]
    assert text.isascii()
    assert len(text) <= 1024
    assert text.endswith("do not wait for the checks.")


def test_the_worlds_differ_only_by_the_app() -> None:
    """`forked_world` is the world of `test_fork.py` with the App: what differs in the answers follows from it alone."""
    plain, with_app = reader_world(), forked_world()
    assert plain["repositories"] == with_app["repositories"]
    assert plain["users"] == with_app["users"]
