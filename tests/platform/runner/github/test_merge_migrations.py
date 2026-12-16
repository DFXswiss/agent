"""U-RUN-github (ADR-855): `github.merge` refuses a merge that would leave the base's migration series with a number
twice, a gap or another finding of `migration_numbers.assess` - read at the merge from the current tip of the base, in
the pre-check and again right before the merge call under a lock per repository and base, whether or not any CI ran.
Through the operation pipeline against the GitHub double, a mock transport for GitHub's failures, and the message of
`keeper_migrations.merge_refusal` (the branch keeper's note)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from agent_doubles.github.repos import CheckRun, Review
from agent_runner.github import app, automerge, merge, ops
from agent_runner.github.client import GitHubOptions
from agent_runner.github.keeper_migrations import MERGE_STEPS, MESSAGE_MAX, merge_refusal
from agent_runner.github.migration_numbers import Change, Inputs, Released, Series, assess
from agent_runner.operations import records
from agent_runner.operations.extensions import OperationFailed
from agent_runner.operations.settings import WorkgroupSettings

from .conftest import REPO
from .run10_kit import R10, MockDouble, known_user, refused, run10
from .test_merge_base import advance, repo, world

DECLARATION = json.dumps({"series": [{"name": "hub", "dir": "db"}]})
MINE = "db/0002_mine.sql"
HUB = (Series("hub", "db"),)
IDS = (Series("hub", "db", ids=True),)
ID = 20261209120000
FIRST = "This merge would break the migration series of develop. Migration numbers: the new migrations of this branch"
CLOSING = (
    "Rename only this branch's own new migrations and the references to them in this branch's own files; never"
    " change a migration or a reference to a migration or an ADR that is on develop."
)


def merge_params(github: Any) -> dict[str, Any]:
    return {"repo": REPO, "number": 1, "head_sha": str(repo(github).refs["refs/heads/feature"])}


def declaring(github: Any, *more: str) -> None:
    """`main` declares the series `hub` in `db` with `0001_a.sql` (and `more` migrations) after `feature` branched."""
    advance(github, "main", {".agent/migrations.json": DECLARATION, "db/0001_a.sql": "x", **dict.fromkeys(more, "y")})


def message(op: records.Operation) -> str:
    assert op.answer is not None
    text: str = op.answer["error"]["message"]
    return text


# --- the message ---------------------------------------------------------------------------------------------------


def refusal(changes: list[Change], base: list[str], series: tuple[Series, ...] = HUB, **kw: Any) -> str | None:
    found = Inputs(series, {"hub": base}, tuple(changes))
    return merge_refusal(found, assess(series, {"hub": base}, changes, **kw), "develop")


def added(*names: str) -> list[Change]:
    return [Change(f"db/{name}", "added") for name in names]


def test_nothing_blocks() -> None:
    assert refusal(added("0002_b.sql"), ["0001_a.sql"]) is None
    assert refusal([], ["0001_a.sql"]) is None


@pytest.mark.parametrize(
    ("names", "named"),
    [
        # the incident of 2026-12-09: the base took the number since the branch was made
        (
            ["0002_github_delivery_sealed.sql"],
            "hub 0002_github_delivery_sealed.sql: 0002 is taken on develop; rename it to"
            " 0003_github_delivery_sealed.sql.",
        ),
        (["0003_b.sql", "0003_c.sql"], "hub 0003_c.sql: 0003 is used twice in this branch; rename it to 0004_c.sql."),
        (
            ["0005_b.sql"],
            "hub 0005_b.sql: 0005 leaves a gap after the last number on develop; rename it to 0003_b.sql.",
        ),
        (["bad.sql"], "hub bad.sql: the name is not NNNN_<name>.sql; give it the number 0003."),
    ],
)
def test_each_finding_names_its_fix(names: list[str], named: str) -> None:
    found = refusal(added(*names), ["0001_a.sql", "0002_b.sql"])
    assert found == f"{FIRST} do not fit develop: {named} {CLOSING} {MERGE_STEPS}"


def test_the_renames_keep_the_branchs_order() -> None:
    """`0002_a` is taken, `0003_c` would fit: both move, so `0003_c` still runs after `0002_a` (the keeper's plan)."""
    found = refusal(added("0002_a.sql", "0003_c.sql"), ["0001_a.sql", "0002_b.sql"])
    assert found is not None
    assert "to keep their order, rename also db/0003_c.sql -> db/0004_c.sql;" in found
    assert "hub 0002_a.sql: 0002 is taken on develop; rename it to 0003_a.sql." in found


def test_a_changed_base_migration_is_undone() -> None:
    found = refusal([Change("db/0001_a.sql", "modified")], ["0001_a.sql"])
    assert found is not None
    assert (
        "hub 0001_a.sql: it is on develop already and must not change - undo the change and add a new migration"
        " instead." in found
    )


def test_a_repair_the_review_decides_does_not_block() -> None:
    """ADR-504 section 7: while `released.txt` cannot be trusted, the review decides which files are unreleased - the
    merge does not refuse that; another finding of the repair branch still blocks, with the repair's closing."""
    renamed = Change("db/0003_b.sql", "renamed", "db/0002_b.sql", changes=0)
    base = ["0001_a.sql", "0002_a.sql", "0002_b.sql"]
    assert refusal([renamed], base, released={"hub": Released()}) is None
    found = refusal([renamed, *added("bad.sql")], base, released={"hub": Released()})
    assert found is not None
    assert "hub bad.sql: the name is not NNNN_<name>.sql" in found
    assert "This branch repairs a duplicate on develop: move only unreleased migrations" in found
    assert "repair of a duplicate: the review decides" not in found


def test_a_repair_that_changes_the_file_blocks() -> None:
    """ADR-504 section 7 moves a file with its bytes: a rename that also edits the migration blocks, also while the
    review decides which files are unreleased."""
    edited = Change("db/0003_b.sql", "renamed", "db/0002_b.sql", changes=7)
    found = refusal([edited], ["0001_a.sql", "0002_a.sql", "0002_b.sql"], released={"hub": Released()})
    assert found is not None
    assert "hub 0002_b.sql: repair of a duplicate: the review decides which files are unreleased" in found


def test_an_id_repair_that_rewrites_only_its_requirements_does_not_block() -> None:
    """In an ID series the restamp of a repair may rewrite `-- requires:` lines (`Change.requirements_only`)."""
    rewritten = Change(f"db/{ID + 1}_b.sql", "renamed", f"db/{ID}_b.sql", changes=2, requirements_only=True)
    base = [f"{ID}_a.sql", f"{ID}_b.sql"]
    assert refusal([rewritten], base, IDS, released={"hub": Released()}) is None
    edited = Change(f"db/{ID + 1}_b.sql", "renamed", f"db/{ID}_b.sql", changes=2)
    assert refusal([edited], base, IDS, released={"hub": Released()}) is not None


def test_a_repair_that_leaves_a_duplicate_blocks() -> None:
    renamed = Change("db/0002_c.sql", "renamed", "db/0002_b.sql", changes=0)
    found = refusal([renamed], ["0001_a.sql", "0002_a.sql", "0002_b.sql"], released={"hub": Released()})
    assert found is not None
    assert "hub 0002_b.sql: repair of a duplicate: the series is not unique and gapless after it" in found
    assert "This branch repairs a duplicate on develop" in found


def test_id_series() -> None:
    taken = refusal(added(f"{ID}_b.sql"), [f"{ID}_a.sql"], IDS)
    assert taken is not None
    assert f"hub {ID}_b.sql: its ID is not unique" in taken
    assert f"give it the ID {ID + 1}." in taken
    missing = refusal(added(f"{ID + 5}_b.sql"), [f"{ID}_a.sql"], IDS, requires={f"db/{ID + 5}_b.sql": None})
    assert missing is not None
    assert f"hub {ID + 5}_b.sql: a -- requires: line names a migration" in missing


def test_the_bounds_of_a_message() -> None:
    long = added(*(f"{chr(228)}{'x' * 230}{index}.sql" for index in range(4)))
    clipped = refusal(long, ["0001_a.sql"])
    assert clipped is not None
    assert len(clipped) == MESSAGE_MAX
    assert clipped.isascii()
    assert clipped.isprintable()
    assert "?xxx" in clipped  # a character that is not ASCII
    assert clipped.endswith(f"... {MERGE_STEPS}")  # the findings are cut, the way to make the change stays


# --- through the pipeline against the GitHub double -----------------------------------------------------------------


def test_a_free_number_merges(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert op.state == "succeeded", op.answer
        assert repo(github).pulls[1].state == "closed"

    run10(store_dsn, github, tmp_path, body)


def test_a_taken_number_is_refused_before_the_merge(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """The base took `0002` since the branch was made (another merge, no CI): refused in the pre-check with the number
    to take; once the branch renumbered its migration, the merge goes through."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github, "db/0002_other.sql")

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        op = await r.run(sid, "github.merge", merge_params(github))
        assert refused(op) == "merge_outdated"
        assert "hub 0002_mine.sql: 0002 is taken on main; rename it to 0003_mine.sql." in message(op)
        assert repo(github).pulls[1].state == "open"
        advance(github, "feature", {MINE: None, "db/0003_mine.sql": "CREATE TABLE mine ();\n"})
        again = await r.run(sid, "github.merge", merge_params(github), key="renumbered")
        assert again.state == "succeeded", again.answer
        assert repo(github).pulls[1].state == "closed"

    run10(store_dsn, github, tmp_path, body)


def test_a_gap_is_refused(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world(**{"db/0004_mine.sql": "CREATE TABLE mine ();\n"}))
    declaring(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert refused(op) == "merge_outdated"
        assert "hub 0004_mine.sql: 0004 leaves a gap after the last number on main; rename it to 0002_mine.sql." in (
            message(op)
        )

    run10(store_dsn, github, tmp_path, body)


def test_an_untrusted_repair_merges(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """The base has `0002` twice and a `released.txt` with only its seed: the repair that moves the unreleased
    `0002_b` to `0003_b` is the review's decision (ADR-504 section 7), so the merge goes through."""
    data = world(**{"db/0002_b.sql": None, "db/0003_b.sql": "b\n"})
    main = data["repositories"][0]["branches"][0]
    duplicate = {
        "db/0001_a.sql": "a\n",
        "db/0002_a.sql": "a2\n",
        "db/0002_b.sql": "b\n",
        "db/released.txt": "# seed 1\n",
    }
    main["commits"].append({"files": {".agent/migrations.json": DECLARATION, **duplicate}})
    github = start_github(world=data)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


def test_the_base_moves_between_the_pre_check_and_the_merge(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another merge takes `0002` after the pre-check passed: the executor reads the base again right before the merge
    call and refuses; nothing is merged."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github)
    real = merge._decide

    async def racing(client: Any, **kw: Any) -> str:
        if kw["failure"] is OperationFailed:
            advance(github, "main", {"db/0002_other.sql": "z"})
        return await real(client, **kw)

    monkeypatch.setattr(merge, "_decide", racing)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert op.state == "failed", op.answer
        assert op.answer is not None
        assert op.answer["error"]["code"] == "merge_outdated"
        assert "rename it to 0003_mine.sql" in message(op)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


KEY = merge.lock_key(REPO, "main")


@contextlib.asynccontextmanager
async def other_merge(store_dsn: str) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """Another merge of the platform onto `main` holds the store's lock (`merge.TRY_LOCK`) until the block ends."""
    async with await psycopg.AsyncConnection.connect(store_dsn, autocommit=True) as conn:
        await conn.execute("SELECT pg_advisory_lock(hashtext('runner.github.merge'), hashtext(%s))", (KEY,))
        yield conn
        await conn.execute("SELECT pg_advisory_unlock_all()")


def waits(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """Set once the executor found the store's lock taken (`merge._try`)."""
    event = asyncio.Event()
    real = merge._try

    async def trying(conn: Any, key: str) -> bool:
        got = await real(conn, key)
        if not got:
            event.set()
        return got

    monkeypatch.setattr(merge, "_try", trying)
    monkeypatch.setattr(merge, "LOCK_POLL_S", 0.01)
    return event


def failed(op: records.Operation, code: str = "merge_outdated") -> str:
    assert op.state == "failed", op.answer
    assert op.answer is not None
    assert op.answer["error"]["code"] == code
    return message(op)


def test_a_merge_waits_for_the_merge_before_it_on_the_same_base(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The executor waits for the other merge, reads the base once it is free - with the number the other merge took
    - and refuses instead of doubling it."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github)

    async def body(r: R10) -> None:
        waiting = waits(monkeypatch)
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        async with other_merge(store_dsn):
            running = asyncio.create_task(r.run(sid, "github.merge", merge_params(github)))
            await asyncio.wait_for(waiting.wait(), 20)
            advance(github, "main", {"db/0002_other.sql": "z"})  # the other merge lands
        assert "rename it to 0003_mine.sql" in failed(await running)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def test_the_gates_are_read_after_the_wait(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The head moves while the merge waits for the lock: the gates are read once it holds the lock, so the moved head
    is not merged."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github)

    async def body(r: R10) -> None:
        waiting = waits(monkeypatch)
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        async with other_merge(store_dsn):
            running = asyncio.create_task(r.run(sid, "github.merge", merge_params(github)))
            await asyncio.wait_for(waiting.wait(), 20)
            advance(github, "feature", {"docs/late.md": "late\n"})
        assert failed(await running) == merge.OUTDATED
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("held", ["store", "here"])
def test_a_merge_waits_a_bounded_time(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    """The other merge keeps the lock - in the store, or in this process (`merge.here`): after `LOCK_WAIT_S` the merge
    gives up with a retryable `timeout` (`BUSY`), retried by the pipeline and then answered; nothing merged."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github)
    monkeypatch.setattr(merge, "LOCK_WAIT_S", 0.2)
    monkeypatch.setattr(merge, "LOCK_POLL_S", 0.01)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        if held == "store":
            async with other_merge(store_dsn):
                op = await r.run(sid, "github.merge", merge_params(github))
        else:
            lock = merge.here(KEY)
            await lock.acquire()
            try:
                op = await r.run(sid, "github.merge", merge_params(github))
            finally:
                lock.release()
        assert failed(op, "timeout") == merge.BUSY.format(base="main")
        assert op.answer is not None
        assert op.answer["error"]["retryable"] is True
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("declared", [True, False])
def test_the_base_changes_while_the_merge_waits(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared: bool
) -> None:
    """The pull request was retargeted after the executor's first read: on a declaring base the lock it holds is the
    old base's; on a base without series the new base may declare some and was not checked - refused either way."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    if declared:
        declaring(github)
    real = merge._decide

    async def retargeted(client: Any, **kw: Any) -> str:
        found = await real(client, **kw)
        return "other" if kw["failure"] is OperationFailed else found

    monkeypatch.setattr(merge, "_decide", retargeted)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        assert failed(await r.run(await r.session(), "github.merge", merge_params(github))) == merge.RETARGETED
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def test_a_failed_unlock_keeps_the_refusal(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base took the number after the pre-check and the unlock fails: the operation answers the refusal with the
    number to take, not the store's error."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github)
    real = merge._decide

    async def racing(client: Any, **kw: Any) -> str:
        if kw["failure"] is OperationFailed:
            advance(github, "main", {"db/0002_other.sql": "z"})
        return await real(client, **kw)

    monkeypatch.setattr(merge, "_decide", racing)
    monkeypatch.setattr(merge, "UNLOCK", "SELECT no_such_function(%s)")

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert "rename it to 0003_mine.sql" in failed(op)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("declared", [True, False])
def test_the_merge_call_reads_nothing_the_gates_read(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared: bool
) -> None:
    """A company account's App merging a workflow change widens its token by `workflows` (ADR-681 section 2); the merge
    call runs while the gates' reading scope is open, and its token still holds nothing the gates read."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    if declared:
        declaring(github)
    head = str(repo(github).refs["refs/heads/feature"])
    repo(github).check_runs.append(CheckRun(902, "ci", head, "completed", "success"))
    seen: list[frozenset[str]] = []
    real = ops.data_client

    @contextlib.asynccontextmanager
    async def widened(context: Any, operation: Any, data: Any, *_names: str) -> AsyncIterator[Any]:
        seen.append(app.READING.get())
        async with real(context, operation, data) as client:
            yield client

    async def widens(*_args: Any) -> bool:
        return True

    monkeypatch.setattr(merge, "_app_widens", widens)
    monkeypatch.setattr(ops, "widened_client", widened)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[], merge_criteria={"checks_green": True})
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert op.state == "succeeded", op.answer
        assert seen == [frozenset()]

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("where", ["unlock", "release"])
def test_a_failure_after_the_merge_call_keeps_the_merge(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """The store fails while the lock is let go after GitHub merged (the unlock, or anything after it): the merge that
    happened is answered as merged, never as a failure."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github)
    if where == "unlock":
        monkeypatch.setattr(merge, "UNLOCK", "SELECT no_such_function(%s)")
    else:
        real = merge.serialised

        @contextlib.asynccontextmanager
        async def failing(pool: Any, key: str, base_ref: str) -> AsyncIterator[None]:
            async with real(pool, key, base_ref):
                yield
            raise RuntimeError("the store went away")

        monkeypatch.setattr(merge, "serialised", failing)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        op = await r.run(sid, "github.merge", merge_params(github))
        assert op.state == "succeeded", op.answer
        assert repo(github).pulls[1].state == "closed"
        if where == "unlock":  # the failed unlock left nothing behind: the connection was closed, its lock went
            async with await psycopg.AsyncConnection.connect(store_dsn, autocommit=True) as conn:
                found = await (await conn.execute(merge.TRY_LOCK, (KEY,))).fetchone()
                assert found == (True,)

    run10(store_dsn, github, tmp_path, body)


def test_the_gates_already_read_the_pull_request(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """With a gate that reads the pull request (GitHub approvals) the check reads its files with the gates' client."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github, "db/0002_other.sql")
    head = str(repo(github).refs["refs/heads/feature"])
    repo(github).reviews.append(Review(901, 1, "other-user", "APPROVED", head, "", 1_800_000_000))

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[], merge_criteria={"github_approvals": 1})
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert refused(op) == "merge_outdated"
        assert "rename it to 0003_mine.sql" in message(op)

    run10(store_dsn, github, tmp_path, body)


def test_every_caller_reads_the_files_with_its_own_client() -> None:
    """The migration check opens no client of its own (ADR-1153): the gates' reads of every merge hold the pull
    request's files through the light-check rule's reads, auto-merge's facts client through its `READS`."""
    assert merge.LIGHT_READS >= merge.MIGRATION_READS
    assert merge.gate_reads(WorkgroupSettings(frozenset(), (), False), None, REPO) >= merge.MIGRATION_READS
    assert frozenset(automerge.READS) >= merge.MIGRATION_READS


def test_the_files_client_finds_no_credential(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client that reads the pull request's files (`merge.MIGRATION_READS`, the gates' client of the merge) finds
    no usable credential: the operation waits for the task owner's connection (held `github_connection`); nothing is
    merged."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github)
    real = ops.identity_client

    def opening(*args: Any, **kw: Any) -> Any:
        if app.READING.get() >= merge.MIGRATION_READS:  # the client that reads the files
            raise ops.NotConnected
        return real(*args, **kw)

    monkeypatch.setattr(ops, "identity_client", opening)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert (op.state, op.held_reason, op.answer) == ("received", "github_connection", None)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("declaration", ["not json", None])
def test_no_check_without_a_fitting_declaration(
    store_dsn: str, start_github: Any, tmp_path: Path, declaration: str | None
) -> None:
    """A declaration that does not fit (the static check of the base reports it; refusing would refuse its fix too) or
    a pull request that touches no migration directory: nothing is checked, the merge goes through."""
    extra = {MINE: "x"} if declaration else {}
    github = start_github(world=world(**extra))
    advance(github, "main", {".agent/migrations.json": declaration or DECLARATION, "db/0002_other.sql": "y"})

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


# --- GitHub fails while the check reads --------------------------------------------------------------------------

HEAD = "a" * 40
PULL = {
    "state": "open",
    "merged": False,
    "draft": False,
    "head": {"sha": HEAD, "ref": "feature"},
    "base": {"ref": "main"},
}
UNREAD = "GitHub could not be read for the merge."


def handler(files: tuple[int, Any]) -> Callable[[httpx.Request], httpx.Response]:
    content = base64.b64encode(DECLARATION.encode()).decode()

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/contents/.agent/migrations.json"):
            return httpx.Response(200, json={"encoding": "base64", "content": content})
        if path.endswith("/pulls/1/files"):
            return httpx.Response(files[0], json=files[1])
        if path.endswith("/pulls/1"):
            return httpx.Response(200, json=PULL)
        if path.endswith(f"/repos/{REPO}"):
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main", "private": True})
        return httpx.Response(404, json={})

    return handle


@pytest.mark.parametrize(
    ("files", "code", "text"),
    [
        ((500, {}), "upstream_error", "GitHub did not answer properly within 15 minutes."),  # held, then given up
        ((404, {}), "not_found", "The pull request does not exist."),
        ((200, {"x": 1}), "upstream_error", UNREAD),
    ],
)
def test_github_fails_while_the_check_reads(
    store_dsn: str, tmp_path: Path, files: tuple[int, Any], code: str, text: str
) -> None:
    """The pull request's files cannot be read (GitHub fails, does not find them or answers no list): the merge is
    refused with the pre-check's own answer, never let through unchecked."""

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handler(files)))
        op = await r.run(await r.session(), "github.merge", {"repo": REPO, "number": 1, "head_sha": HEAD})
        if files[0] >= 500:
            op = await r.ok.gave_up(op)  # GitHub failed: held first (HOT-52)
        assert refused(op) == code
        assert message(op) == text

    run10(store_dsn, MockDouble(), tmp_path, body)
