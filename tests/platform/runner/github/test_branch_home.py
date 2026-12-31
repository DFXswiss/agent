"""U-RUN-github (HOT-33 addendum of 2026-12-31): a task's branch lies in the repository itself whenever an account of
the task may write it (`agent_runner.github.branch_home`), through the operation pipeline against the GitHub double.

The world: the task owner's own account signs but may only read the repository; the organization's GitHub App, enabled
for the workgroup, may write it. Nobody names an identity. Branch, commit, push and pull request go to the repository
with the App, whether or not the own account has a fork or could make one. Without the App the way through the fork is
as before and says what will not run (`fork.notice`). A branch the task already has in its fork stays there."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.credentials import acting, cache, identities
from agent_runner.credentials.identities import Identity
from agent_runner.github import branch_home, fork, gitdata, identity
from agent_runner.github.branch_home import PULL_TYPE
from agent_runner.github.client import GitHubError
from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import store_scope_key
from agent_runner.subagents import guest_features
from agent_runner.sync.http import HubTransportError

from ..credentials.identity_kit import ORG_A, choose, identity_body
from ..credentials.kit import ALICE, ck
from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, refused, run10, user_signing_key
from .test_app_pipeline import BOT
from .test_fork import FORK, README, SUMMARY, advance, checked_out, ok, reader_world, refs, writes
from .test_fork import READER as TOKEN
from .test_merge_identity import acted, forked_world, message, started

WORK = "refs/heads/work"
CREATE = {"repo": REPO, "branch": "work", "from": "main"}
PULL = {"repo": REPO, "head": "work", "base": "main", "title": "Change", "body": SUMMARY}


async def committed(r: R10, sid: str, text: str) -> Any:
    root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
    if not root.exists():
        await checked_out(r, sid)
    (root / README).write_text(text)
    return await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Change."})


async def pushed(r: R10, sid: str, sha: str) -> Any:
    return await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": sha})


@pytest.mark.parametrize("case", ["a fork exists", "a fork could be made", "no fork possible"])
def test_every_step_goes_to_the_repository_with_the_app(
    store_dsn: str, start_github: Any, tmp_path: Path, case: str
) -> None:
    world = forked_world(fork_exists=case == "a fork exists", allow=case != "no fork possible")
    github = start_github(world=world)
    forks = refs(github, FORK)

    async def body(r: R10) -> None:
        _kit, company, sid = await started(r)
        made = await r.run(sid, "github.create_branch", CREATE)
        assert ok(made, "github.create_branch") == {"branch": "work", "sha": refs(github, REPO)["refs/heads/main"]}
        commit = await committed(r, sid, "changed\n")
        sha = ok(commit, "github.commit")["commit_sha"]
        push = await pushed(r, sid, sha)
        assert refs(github, REPO)[WORK] == sha
        pull = await r.run(sid, "github.create_pull_request", PULL)
        for op, op_type in ((commit, "github.commit"), (push, "github.push"), (pull, "github.create_pull_request")):
            assert not {"fork", "fork_notice"} & ok(op, op_type).keys()
        assert {acted(op) for op in (made, commit, push, pull)} == {company}
        assert refs(github, FORK) == forks
        assert not [path for path in writes(github) if FORK in path or "forks" in path]

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_without_an_account_that_may_write_the_fork_is_used_and_says_what_will_not_run(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, _company, sid = await started(r)
        await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)
        made = ok(await r.run(sid, "github.create_branch", CREATE), "github.create_branch")
        assert {name: made[name] for name in ("fork", "fork_notice")} == fork.notice(REPO, FORK)
        assert "starts no light checks" in made["fork_notice"]
        assert "What helps:" in made["fork_notice"]
        sha = ok(await committed(r, sid, "changed\n"), "github.commit")["commit_sha"]
        assert ok(await pushed(r, sid, sha), "github.push")["fork"] == FORK
        assert WORK not in refs(github, REPO)
        pull = ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")
        assert pull["fork_notice"] == made["fork_notice"]

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_an_account_chosen_for_the_task_is_not_replaced_and_the_refusal_names_the_writer(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        reader = kit.hub.add(identity_body(token=TOKEN, signing_key=user_signing_key()), owner=ALICE)
        await choose(kit.env.pool, enabled=[(company, WG)], task_choice=reader, session_id=sid, task_id=TASK)
        op = await r.run(sid, "github.create_branch", CREATE)
        assert refused(op) == "repo_read_only"
        assert "the platform starts no light checks for a pull request from a fork" in message(op)
        assert message(op).endswith(identity.USE_WRITER.format(identity=company, login=BOT))
        assert writes(github) == []
        named = await r.run(sid, "github.create_branch", {**CREATE, "github_identity": company})
        assert "fork" not in ok(named, "github.create_branch")
        assert WORK in refs(github, REPO)

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize("both", [False, True], ids=["only in the fork", "in both, the fork's tip is the task's"])
def test_a_branch_the_task_has_in_its_fork_stays_there(
    store_dsn: str, start_github: Any, tmp_path: Path, both: bool
) -> None:
    """The App is enabled only after the task made its branch in the fork: its commits and its pull request go on
    there, so nothing of the task is split over two branches. A new branch goes to the repository."""
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)
        ok(await r.run(sid, "github.create_branch", CREATE), "github.create_branch")
        first = ok(await committed(r, sid, "first\n"), "github.commit")["commit_sha"]
        await choose(kit.env.pool, enabled=[(company, WG)], session_id=sid, task_id=TASK)
        # the commit of the fork is pushed there, whatever the repository holds
        assert ok(await pushed(r, sid, first), "github.push")["fork"] == FORK
        if both:
            there = github.double.world.repo("octo-org", "hello")
            assert there is not None
            there.refs[WORK] = there.refs["refs/heads/main"]
        second = ok(await committed(r, sid, "second\n"), "github.commit")
        assert (second["parent_sha"], second["fork"]) == (first, FORK)
        assert ok(await pushed(r, sid, second["commit_sha"]), "github.push")["fork"] == FORK
        pull = ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")
        assert pull["fork"] == FORK
        other = await r.run(sid, "github.create_branch", {**CREATE, "branch": "other"})
        assert "fork" not in ok(other, "github.create_branch")
        assert acted(other) == company

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_a_branch_the_fork_only_copied_is_the_repositorys(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """A fork holds copies of the repository's branches: a tip the task did not make there decides nothing."""
    github = start_github(world=forked_world())
    advance(github, REPO, "topic", {"later.txt": "later\n"})
    assert "refs/heads/topic" in refs(github, FORK)

    async def body(r: R10) -> None:
        _kit, company, sid = await started(r)
        op = await r.run(sid, "github.create_pull_request", {**PULL, "head": "topic"})
        assert "fork" not in ok(op, "github.create_pull_request")
        assert acted(op) == company

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize(
    "route", ["GET /app", "GET /repos/{owner}/{repo}/installation"], ids=["the account check", "the App's rights"]
)
def test_a_failure_of_the_moment_holds_the_operation_and_never_sends_it_to_the_fork(
    store_dsn: str, start_github: Any, tmp_path: Path, route: str
) -> None:
    """GitHub fails while the pre-check asks whether the App may write: that is no answer. The operation waits, and
    once GitHub answers again it goes to the repository."""
    github = start_github(world=forked_world())
    forks = refs(github, FORK)

    async def body(r: R10) -> None:
        _kit, company, sid = await started(r)
        github.faults({"route": route, "kind": "error", "status": 502})
        held = await r.run(sid, "github.create_branch", CREATE)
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
        assert WORK in refs(github, REPO)
        assert refs(github, FORK) == forks

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize(
    ("place", "status", "code", "passes"),
    [
        ("list", 503, "unavailable", True),
        ("record", 503, "unavailable", True),
        ("list", 429, "rate_limited", True),
        ("list", 404, "not_found", False),
        ("record", 403, "forbidden", False),
    ],
)
def test_a_hub_that_cannot_answer_never_sends_a_branch_to_the_fork(  # noqa: PLR0917 - the cases
    store_dsn: str, start_github: Any, tmp_path: Path, place: str, status: int, code: str, passes: bool
) -> None:
    """The App's record is not on this device yet, and the hub gives no list or no record: whether the App may write is
    not known, so nothing goes to the fork. A final refusal is an answer: there is no such record for this device."""
    github = start_github(world=forked_world())
    forks = refs(github, FORK)

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        refusals = kit.hub.list_refusals if place == "list" else kit.hub.refusals
        key = ORG_A if place == "list" else company
        refusals[key] = (status, {"error": code})
        op = await r.run(sid, "github.create_branch", CREATE)
        if not passes:
            assert ok(op, "github.create_branch")["fork"] == FORK
            return
        assert refused(op) == "upstream_error"
        assert message(op) == identity.HUB_FAILED
        assert writes(github) == []
        del refusals[key]
        again = await r.run(sid, "github.create_branch", CREATE)
        assert "fork" not in ok(again, "github.create_branch")
        assert acted(again) == company
        assert refs(github, FORK) == forks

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
    changed nothing else the pipeline remembers (`identities.generation`)."""
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        if cached:
            await identities.sync_owner(kit.env.context, ORG_A)
        await without_key(kit, monkeypatch, comes=comes)
        op = await r.run(sid, "github.create_branch", CREATE)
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
            assert ok(op, "github.create_branch")["fork"] == FORK

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_a_branch_in_the_fork_goes_on_while_the_writers_key_is_on_its_way(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No writer changes where the branch of the fork goes, so its steps do not wait for one; a new branch does."""
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)
        ok(await r.run(sid, "github.create_branch", CREATE), "github.create_branch")
        await choose(kit.env.pool, enabled=[(company, WG)], session_id=sid, task_id=TASK)
        await without_key(kit, monkeypatch)
        commit = ok(await committed(r, sid, "first\n"), "github.commit")
        assert commit["fork"] == FORK
        assert ok(await pushed(r, sid, commit["commit_sha"]), "github.push")["fork"] == FORK
        pull = await r.run(sid, "github.create_pull_request", PULL)
        assert ok(pull, "github.create_pull_request")["fork"] == FORK
        other = await r.run(sid, "github.create_branch", {**CREATE, "branch": "other"})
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
        kit, company, sid = await started(r)
        reader = kit.hub.add(identity_body(token=TOKEN, signing_key=user_signing_key()), owner=ALICE)
        await choose(kit.env.pool, enabled=[(company, WG)], task_choice=reader, session_id=sid, task_id=TASK)
        op = await r.run(sid, "github.create_pull_request", {**PULL, "head": "topic"})
        assert "fork" not in ok(op, "github.create_pull_request")
        assert acted(op) == reader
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
    own_fork = github.double.world.repo("octo-user", FORK.partition("/")[2])
    assert own_fork is not None
    own_fork.refs["refs/heads/mine"] = own_fork.refs["refs/heads/main"]
    advance(github, FORK, "mine", {"mine.txt": "mine\n"})

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        opened = ok(await r.run(sid, "github.create_pull_request", {**PULL, "head": "topic"}), PULL_TYPE)["number"]
        change = {"repo": REPO, "number": opened, "title": "Another title"}
        op = await r.run(sid, "github.update_pull_request", change)
        assert ok(op, "github.update_pull_request")["title"] == "Another title"
        assert acted(op) == company

        own = await r.run(sid, "github.create_pull_request", {**PULL, "head": "mine"})
        made = ok(own, PULL_TYPE)
        assert made["fork"] == FORK
        op = await r.run(sid, "github.update_pull_request", {**change, "number": made["number"]})
        assert ok(op, "github.update_pull_request")["title"] == "Another title"
        assert acted(op) == acted(own) != company

        reader = kit.hub.add(identity_body(token=TOKEN, signing_key=user_signing_key()), owner=ALICE)
        await choose(kit.env.pool, enabled=[(company, WG)], task_choice=reader, session_id=sid, task_id=TASK)
        op = await r.run(sid, "github.update_pull_request", {**change, "title": "A third title"})
        assert refused(op) == "repo_read_only"
        assert f"{BOT} opened pull request #{opened}" in message(op)
        assert message(op).endswith(identity.USE_WRITER.format(identity=company, login=BOT))

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


READS: dict[str, Any] = {"permissions": {"pull": True, "triage": False, "push": False}}
TRIAGES: dict[str, Any] = {"permissions": {"pull": True, "triage": True, "push": False}}
WRITES: dict[str, Any] = {"permissions": {"pull": True, "triage": True, "push": True}}
OF_APP = {"user": {"login": BOT}, "pull_request": {}}


@pytest.mark.parametrize(
    ("op_type", "params", "rights", "found", "writer", "needed"),
    [
        ("github.update_pull_request", {"body": "Text."}, READS, OF_APP, BOT, True),
        ("github.update_pull_request", {"title": "Title"}, TRIAGES, OF_APP, BOT, True),
        ("github.update_pull_request", {"draft": True}, READS, OF_APP, BOT, True),
        ("github.update_pull_request", {"draft": False}, READS, OF_APP, BOT, False),
        ("github.update_pull_request", {"labels": []}, READS, OF_APP, BOT, False),
        ("github.update_pull_request", {"body": "Text."}, WRITES, OF_APP, BOT, False),
        ("github.update_pull_request", {"body": "Text."}, READS, {"user": {"login": "other"}}, BOT, False),
        ("github.update_pull_request", {"body": "Text."}, READS, {"user": None}, BOT, False),
        ("github.update_pull_request", {"body": "Text."}, READS, OF_APP, None, False),
        ("github.update_pull_request", {"body": "Text."}, READS, GitHubError("not_found", status=404), BOT, False),
        ("github.update_issue", {"state": "closed"}, READS, OF_APP, BOT, True),
        ("github.update_issue", {"state": "closed"}, TRIAGES, OF_APP, BOT, False),
        ("github.update_issue", {"state": "closed"}, READS, {"user": {"login": BOT}}, BOT, False),
        ("github.update_issue", {"title": "Title"}, READS, OF_APP, BOT, False),
    ],
    ids=[
        "text",
        "title with triage",
        "back to a draft",
        "ready is the hub's",
        "labels",
        "the account writes itself",
        "of another account",
        "without an author",
        "no writer",
        "unreadable",
        "closing",
        "closing with triage",
        "an issue",
        "no state",
    ],
)
def test_which_change_of_a_pull_request_needs_the_writer(  # noqa: PLR0917 - the cases
    monkeypatch: pytest.MonkeyPatch,
    op_type: str,
    params: dict[str, Any],
    rights: dict[str, Any],
    found: Any,
    writer: str | None,
    needed: bool,
) -> None:
    if needed:
        with pytest.raises(identity.WriterNeeded) as raised:
            change(monkeypatch, op_type, params, rights, found=found, writer=writer)
        assert f"{BOT} opened pull request #7" in raised.value.cause
    else:
        change(monkeypatch, op_type, params, rights, found=found, writer=writer)


def test_a_failure_of_the_moment_while_the_pull_request_is_read_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(GitHubError) as raised:
        change(monkeypatch, "github.update_pull_request", {"body": "Text."}, READS, found=BROKEN, writer=BOT)
    assert raised.value is BROKEN


def change(
    monkeypatch: pytest.MonkeyPatch,
    op_type: str,
    params: dict[str, Any],
    rights: dict[str, Any],
    *,
    found: Any,
    writer: str | None,
) -> None:
    """`branch_home.changes_here` with GitHub's answer to the read of number 7 (or its failure) and the writer given."""

    async def answered(_method: str, path: str) -> Any:
        assert path == f"/repos/{REPO}/{'pulls' if op_type == 'github.update_pull_request' else 'issues'}/7"
        if isinstance(found, Exception):
            raise found
        return SimpleNamespace(data=found)

    async def login(_client: Any) -> str:
        return "octo-user"

    async def other_writer(*_args: Any) -> Any:
        return None if writer is None else SimpleNamespace(login=writer)

    monkeypatch.setattr(fork, "login", login)
    monkeypatch.setattr(identity, "other_writer", other_writer)
    request: Any = SimpleNamespace(operation=SimpleNamespace(type=op_type), params={"number": 7, **params})
    client: Any = SimpleNamespace(company_app=None, web_url="https://github.example", request=answered)
    asyncio.run(branch_home.changes_here(request, client, REPO, rights))


BROKEN = GitHubError("server_error", status=502, retryable=True)
REFUSED = GitHubError("not_found", status=404)
IN_FORK = {"commit_sha": "f" * 40, "fork": FORK}


@pytest.mark.parametrize("here", [None, "a" * 40], ids=["not in the repository", "in the repository"])
@pytest.mark.parametrize(
    "failure",
    [fork.Unreachable(FORK, REFUSED), fork.LookupFailed("GET /user/repos", REFUSED), REFUSED, BROKEN],
    ids=["unreachable", "lookup failed", "refused", "of the moment"],
)
def test_a_fork_that_cannot_be_read_holds_only_a_branch_the_repository_has_not(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, here: str | None
) -> None:
    """The way through the fork then names the failure; a failure of the moment is raised as it is (HOT-52)."""

    async def find(*_args: Any) -> Any:
        raise failure

    def stays() -> bool:
        return stays_with(monkeypatch, find=find, tips={REPO: here})

    if failure is BROKEN:
        with pytest.raises(GitHubError) as raised:
            stays()
        assert raised.value is BROKEN
    else:
        assert stays() is (here is None)


@pytest.mark.parametrize(
    ("tips", "made", "commit", "expected"),
    [
        ({REPO: None, FORK: "f" * 40}, None, None, True),
        ({REPO: "a" * 40, FORK: "f" * 40}, IN_FORK, None, True),
        ({REPO: "a" * 40, FORK: "f" * 40}, {"commit_sha": "f" * 40}, None, False),
        ({REPO: "a" * 40, FORK: "f" * 40}, None, None, False),
        ({REPO: None, FORK: None}, None, None, False),
        ({REPO: None, FORK: None}, IN_FORK, "f" * 40, True),
        ({REPO: None, FORK: "f" * 40}, {"commit_sha": "f" * 40}, "f" * 40, False),
        ({REPO: None, FORK: "f" * 40}, None, "e" * 40, True),
    ],
    ids=[
        "only in the fork",
        "in both, made in the fork",
        "in both, made in the repository",
        "in both, made by nobody of the task",
        "in none",
        "the pushed commit was made in the fork",
        "the pushed commit was made in the repository",
        "a pushed commit nobody of the task made, the branch only in the fork",
    ],
)
def test_where_a_branch_stays(
    monkeypatch: pytest.MonkeyPatch,
    tips: dict[str, str | None],
    made: dict[str, Any] | None,
    commit: str | None,
    expected: bool,
) -> None:
    async def find(*_args: Any) -> Any:
        return {"full_name": FORK}

    assert stays_with(monkeypatch, find=find, tips=tips, made=made, commit=commit) is expected


@pytest.mark.parametrize(("op_type", "chosen"), [(PULL_TYPE, True), (PULL_TYPE, False), ("github.push", True)])
def test_only_a_pull_request_of_a_chosen_account_needs_no_writer(
    monkeypatch: pytest.MonkeyPatch, op_type: str, chosen: bool
) -> None:
    async def find(*_args: Any) -> Any:
        return None

    found = stays_with(monkeypatch, find=find, tips={REPO: "a" * 40}, op_type=op_type, chosen=chosen)
    assert found is (op_type == PULL_TYPE and chosen)


def stays_with(
    monkeypatch: pytest.MonkeyPatch,
    *,
    find: Any,
    tips: dict[str, str | None],
    made: dict[str, Any] | None = None,
    commit: str | None = None,
    op_type: str = "github.push",
    chosen: bool = False,
) -> bool:
    """`branch_home._stays` with GitHub's answers given: the search for the fork, the tips of the branch by repository
    and the result of the task's `github.commit`."""

    async def login(_client: Any) -> str:
        return "octo-user"

    async def tip(_client: Any, repo: str, _branch: str) -> str | None:
        return tips[repo]

    async def result(*_args: Any) -> dict[str, Any] | None:
        return made

    monkeypatch.setattr(fork, "login", login)
    monkeypatch.setattr(fork, "find", find)
    monkeypatch.setattr(gitdata, "tip", tip)
    monkeypatch.setattr(branch_home, "_made", result)
    monkeypatch.setattr(identity, "current", lambda: SimpleNamespace(chosen=chosen))
    request: Any = SimpleNamespace(operation=SimpleNamespace(type=op_type))
    client: Any = None
    return asyncio.run(branch_home._stays(request, client, REPO, "work", commit))


@pytest.mark.parametrize(
    ("failure", "passes"),
    [
        (identity.AccountUnread("upstream_error"), True),
        (BROKEN, True),
        (REFUSED, False),
        (CheckFailed("identity_unavailable"), False),
    ],
    ids=["the account unread", "of the moment", "refused", "another account"],
)
def test_whoever_must_be_sure_gets_the_failure_of_the_moment(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, passes: bool
) -> None:
    """`identity.may_write`: without `sure` every failure is no right to write, as before."""

    async def check(*_args: Any) -> None:
        raise failure

    monkeypatch.setattr(identity, "check_account", check)
    item: Any = identity.Keyed(Identity("w", ALICE, "org", False, 1, {}), identity.TASK_ORG, 103, "octo-bot")
    operation: Any = SimpleNamespace(type="github.push")
    monkeypatch.setattr(acting, "identity_user", lambda _operation: ALICE)

    def asked(*, sure: bool) -> bool:
        return asyncio.run(identity.may_write(None, operation, item, REPO, sure=sure))

    assert asked(sure=False) is False
    if passes:
        with pytest.raises(type(failure)) as raised:
            asked(sure=True)
        assert raised.value is failure
    else:
        assert asked(sure=True) is False


def test_a_hub_that_cannot_be_reached_is_no_answer_either(monkeypatch: pytest.MonkeyPatch) -> None:
    async def loaded(_context: Any) -> None:
        return None

    async def keyed_writer(*_args: Any, **named: Any) -> Any:
        assert named == {"skip": "own", "sure": True}
        raise HubTransportError("hub_unreachable")

    monkeypatch.setattr(identity, "loaded", loaded)
    monkeypatch.setattr(identity, "keyed_writer", keyed_writer)
    monkeypatch.setattr(identity, "current", lambda: SimpleNamespace(identity_id="own"))
    request: Any = SimpleNamespace(context=None, operation=None, session=None)
    with pytest.raises(CheckFailed) as refusal:
        asyncio.run(identity.other_writer(request, REPO))
    assert (refusal.value.code, refusal.value.message) == ("upstream_error", identity.HUB_FAILED)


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
