"""The repositories of the overview setting in the reader's list (ADR-1516 section 2, `agent_hub.pulls.sync`) and the
coordination of A38 that leaves them out, on a real PostgreSQL."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import timedelta
from types import MappingProxyType, SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub import github_access
from agent_hub.db.pool import open_pool
from agent_hub.glance import check as glance_check
from agent_hub.jobs import wakes
from agent_hub.pulls import core_repos, handoff, overview, store, sync, tasks
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.records import outside_hold
from agent_hub.tasks import obligations
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, HubDatabase
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.measured import measured

ORG = "01a2742e-0000-7000-8000-0000000000aa"
OTHER_ORG = "01a2742e-0000-7000-8000-0000000000bb"
USER = "01a2742e-0000-7000-8000-0000000000cc"
AGENT = CoreRepo("DFXswiss/Agent", None, ("develop", "staging", "main"))
API = CoreRepo(None, "api", ("develop", "main"))
ALIASES: Mapping[str, str] = MappingProxyType({"api": "example-org/backend"})


def write(
    connection: psycopg.Connection[Any],
    names: list[str],
    *,
    at: float = 0.0,
    entries: tuple[CoreRepo, ...] = (AGENT, API),
) -> sync.SyncResult:
    with connection.transaction():
        return sync.write_list(
            connection, ORG, entries, ALIASES, FIXED_NOW + timedelta(seconds=at), overview_names=names
        )


def listed(connection: psycopg.Connection[Any]) -> list[tuple[Any, ...]]:
    return connection.execute(
        "SELECT full_name, alias, coordinated, unlisted_at IS NULL FROM hub.core_repo WHERE org_id = %s"
        " ORDER BY full_name, listed_at",
        (ORG,),
    ).fetchall()


def test_the_settings_repositories_that_the_file_does_not_take_are_read_without_coordination(
    writer: psycopg.Connection[Any],
) -> None:
    names = ["Example-Org/App", "dfxswiss/AGENT", "Example-Org/Backend", "example-org/app", "example-org/docs"]
    result = write(writer, names)
    assert result.listed == ("dfxswiss/agent", "alias:api", "example-org/app", "example-org/docs")
    assert listed(writer) == [
        ("dfxswiss/agent", None, True, True),
        ("example-org/app", None, False, True),
        # the alias's repository is the file's: one row, coordinated
        ("example-org/backend", "api", True, True),
        ("example-org/docs", None, False, True),
    ]
    # no branches for a repository read only for the overview
    assert writer.execute(
        "SELECT count(*) FROM hub.core_branch b JOIN hub.core_repo r ON r.id = b.repo_id"
        " WHERE r.full_name IN ('example-org/app', 'example-org/docs')"
    ).fetchone() == (0,)
    # a second pass with the same setting changes nothing
    assert write(writer, names, at=1) == sync.SyncResult()


def test_a_repository_that_moves_between_the_file_and_the_setting_keeps_its_row(
    writer: psycopg.Connection[Any],
) -> None:
    docs = CoreRepo("example-org/docs", None, ("main",))
    write(writer, ["example-org/docs"])
    [(first,)] = writer.execute("SELECT id FROM hub.core_repo WHERE full_name = 'example-org/docs'").fetchall()
    write(writer, ["example-org/docs"], at=1, entries=(AGENT, API, docs))
    assert writer.execute(
        "SELECT id, coordinated, unlisted_at IS NULL FROM hub.core_repo WHERE full_name = 'example-org/docs'"
    ).fetchall() == [(first, True, True)]
    write(writer, ["example-org/docs"], at=2)
    assert writer.execute(
        "SELECT id, coordinated, unlisted_at IS NULL FROM hub.core_repo WHERE full_name = 'example-org/docs'"
    ).fetchall() == [(first, False, True)]
    # dropped from both: unlisted on its row; named again: listed again on that row, as the setting says
    result = write(writer, [], at=3)
    assert result.unlisted == ("example-org/docs",)
    assert write(writer, ["example-org/docs"], at=4).relisted == ("example-org/docs",)
    assert writer.execute(
        "SELECT id, coordinated, unlisted_at IS NULL FROM hub.core_repo WHERE full_name = 'example-org/docs'"
    ).fetchall() == [(first, False, True)]


def test_the_entries_of_the_setting_are_taken_once_in_its_order() -> None:
    wanted = sync.targets((AGENT, API), ALIASES)
    assert sync.overview_entries(["B/x", "a/Y", "b/X", "dfxswiss/agent", "example-org/BACKEND"], wanted) == [
        CoreRepo("b/x", None, ()),
        CoreRepo("a/y", None, ()),
    ]


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Any]:
    opened = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    try:
        yield opened
    finally:
        opened.close()


def context(pool: Any, org: str | None) -> Any:
    config = SimpleNamespace(core_repos_org=org, core_repo_aliases=ALIASES)
    return SimpleNamespace(pool=pool, clock=FixedClock(), config=config)


def set_overview(connection: psycopg.Connection[Any], org: str, names: list[str]) -> None:
    with connection.transaction():
        overview.put(connection, UUID(org), UUID(USER), names, now=FIXED_NOW)


def test_the_jobs_read_the_core_organizations_setting_only(pool: Any, writer: psycopg.Connection[Any]) -> None:
    set_overview(writer, ORG, ["example-org/extra"])
    set_overview(writer, OTHER_ORG, ["example-org/foreign"])
    result = sync.sync_repos(context(pool, ORG))
    assert result is not None
    assert "example-org/extra" in result.listed
    names = {row[0] for row in writer.execute("SELECT full_name FROM hub.core_repo").fetchall()}
    assert "example-org/extra" in names
    assert "example-org/foreign" not in names
    # the list follows the setting: the job `pulls.sync_overview` writes nothing, also for another organization's change
    assert sync.sync_overview(context(pool, ORG)) is None
    set_overview(writer, OTHER_ORG, ["example-org/foreign", "example-org/other"])
    assert sync.sync_overview(context(pool, ORG)) is None
    assert sync.sync_overview(context(pool, None)) is None


def test_the_overview_job_writes_the_list_once_it_lags_the_setting(pool: Any, writer: psycopg.Connection[Any]) -> None:
    """ADR-1191 V51: the save writes no list; the job `pulls.sync_overview` lists a repository the setting adds and
    unlists one it drops, and then writes nothing."""
    assert sync.sync_repos(context(pool, ORG)) is not None
    set_overview(writer, ORG, ["Example-Org/Extra", "example-org/second", "DFXswiss/agent"])
    # a save writes no list: the setting's new repositories have no row until the job's pass
    names = {row[0] for row in writer.execute("SELECT full_name FROM hub.core_repo").fetchall()}
    assert "example-org/extra" not in names
    added = sync.sync_overview(context(pool, ORG))
    assert added is not None
    assert added.listed == ("example-org/extra", "example-org/second")
    assert sync.sync_overview(context(pool, ORG)) is None
    set_overview(writer, ORG, ["example-org/second"])
    dropped = sync.sync_overview(context(pool, ORG))
    assert dropped is not None
    assert (dropped.listed, dropped.unlisted) == ((), ("example-org/extra",))
    assert sync.sync_overview(context(pool, ORG)) is None
    rows = {row[0]: row[2:] for row in listed(writer) if row[0] in ("dfxswiss/agent", "example-org/extra")}
    # the file's repository stays coordinated; the dropped one keeps its row, unlisted (E-66)
    assert rows == {"dfxswiss/agent": (True, True), "example-org/extra": (False, False)}


def test_a_changed_list_lets_the_holds_outside_the_core_repositories_follow(
    pool: Any, writer: psycopg.Connection[Any]
) -> None:
    """Review 1 of #4999: which `off` counts for a pull request depends on whether its repository is listed, and a pass
    that listed or unlisted one woke nobody, so who can merge followed only with the timed pass of that job."""
    woken = wakes(outside_hold.FOLLOW_JOB)

    def woke() -> bool:
        nonlocal woken
        before, woken = woken, wakes(outside_hold.FOLLOW_JOB)
        return woken > before

    sync.sync_repos(context(pool, ORG))
    assert woke()
    sync.sync_repos(context(pool, ORG))  # the same list
    assert not woke()
    for names in (["example-org/extra"], [], ["example-org/extra"]):  # listed, unlisted, listed again
        set_overview(writer, ORG, names)
        assert not woke()
        assert sync.sync_overview(context(pool, ORG)) is not None
        assert woke()
    assert sync.sync_overview(context(pool, ORG)) is None
    assert not woke()


def _in_effect(pool: Any) -> tuple[frozenset[str], set[str], set[str]]:
    """The organization's authorized list (`github_access.AUTHORIZED`), the repositories the reader reads
    (`store.listed`) and those a webhook delivery is handed to (`handoff.listed_repos`), as committed now."""
    with pool.connection() as connection:
        scope = github_access.Scope(ORG)
        scope.set_installed(frozenset({"example-org/extra", "example-org/never-listed", "dfxswiss/agent"}))
        scope.refresh(connection)
        read = {str(repo.full_name) for repo in store.listed(connection) if repo.full_name is not None}
        handed = {
            name
            for name in ("example-org/extra", "example-org/never-listed", "dfxswiss/agent")
            if handoff.listed_repos(connection, name)
        }
        return scope.repos, read, handed


def _pending(pool: Any) -> bool | None:
    with pool.connection() as connection:
        return sync.pending(connection, context(pool, ORG).config, UUID(ORG))


@contextmanager
def _list_lock_held(pool: Any) -> Iterator[None]:
    """Another transaction holds the lock of the reader's list (a pass of `sync_repos`) until the block ends."""
    with pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (sync.LOCK_KEY,))
        yield


def test_a_removal_is_in_effect_at_the_saves_commit_while_the_list_lock_is_held(
    pool: Any, writer: psycopg.Connection[Any]
) -> None:
    """Point 1 of the review of 96dd8d2 (ADR-1191 V51): the save writes no list, so a repository it removes stays
    listed until a pass of `pulls.sync_overview`. It is out of the authorized scope, the reader's reads and the webhook
    hand-off at the save's commit (`github_access.IN_EFFECT`), also while another transaction holds the lock of the list
    and the pass cannot write; a repository named again before the pass is in effect again at once, and one named again
    after the pass unlisted it only once a pass listed it again. A name of the setting never authorizes by itself, and
    `pending` tells the Agent API whether the list lags. The job never waits for the held lock."""
    assert sync.sync_repos(context(pool, ORG)) is not None
    set_overview(writer, ORG, ["example-org/extra", "example-org/never-listed"])
    assert sync.sync_overview(context(pool, ORG)) is not None
    assert _pending(pool) is False
    with pool.connection() as connection:  # never listed: the setting alone authorizes nothing
        connection.execute(
            "UPDATE hub.core_repo SET unlisted_at = %s WHERE full_name = 'example-org/never-listed'", (FIXED_NOW,)
        )
    repos, read, handed = _in_effect(pool)
    assert "example-org/extra" in repos
    assert "example-org/extra" in read
    assert "example-org/extra" in handed
    assert "example-org/never-listed" not in repos | read | handed
    assert "dfxswiss/agent" in repos
    assert "dfxswiss/agent" in handed
    with _list_lock_held(pool):
        set_overview(writer, ORG, ["example-org/never-listed"])  # removes extra
        repos, read, handed = _in_effect(pool)
        assert "example-org/extra" not in repos | read | handed
        assert "dfxswiss/agent" in repos
        started = time.perf_counter()
        assert sync.sync_overview(context(pool, ORG)) is None  # the lock is held: no wait, nothing written
        measured("overview_sync.pass_beside_lock", time.perf_counter() - started)  # judged by that row alone
        assert _pending(pool) is True
        set_overview(writer, ORG, ["example-org/never-listed", "example-org/extra"])  # named again before a pass
        assert "example-org/extra" in _in_effect(pool)[0]
        set_overview(writer, ORG, ["example-org/never-listed"])
    # the lock is free: the pass unlists extra; named again now, it is out of effect until the next pass lists it
    removed = sync.sync_overview(context(pool, ORG))
    assert removed is not None
    assert "example-org/extra" in removed.unlisted
    set_overview(writer, ORG, ["example-org/never-listed", "example-org/extra"])
    assert "example-org/extra" not in _in_effect(pool)[0]
    assert _pending(pool) is True
    again = sync.sync_overview(context(pool, ORG))
    assert again is not None
    assert "example-org/extra" in again.relisted
    assert "example-org/extra" in _in_effect(pool)[0]


def _second_first_save(pool: Any, names: list[str], done: dict[str, Any]) -> None:
    with pool.connection() as connection, connection.transaction():
        done["changed"] = overview.put(connection, UUID(ORG), UUID(USER), names, now=FIXED_NOW)


def _overview_audits(writer: psycopg.Connection[Any]) -> list[Any]:
    return [
        row[0]
        for row in writer.execute(
            "SELECT detail FROM hub.audit WHERE action = 'org.pull_overview' AND org_id = %s ORDER BY seq", (ORG,)
        ).fetchall()
    ]


@pytest.mark.parametrize(
    ("second", "changed", "audits"),
    [
        (["example-org/a", "example-org/b"], False, [{"before_count": 0, "count": 2}]),
        (["example-org/c"], True, [{"before_count": 0, "count": 2}, {"before_count": 2, "count": 1}]),
    ],
)
def test_two_first_saves_of_one_organization_are_ordered_by_the_row(
    pool: Any, writer: psycopg.Connection[Any], second: list[str], changed: bool, audits: list[Any]
) -> None:
    """Review 1 of #1889 (L2): without a row the save's row lock locks nothing; two concurrent first saves meet at the
    insert. The second waits for the first one's commit (another save of the same organization, never another
    transaction's lock) and then reads its row: an equal list is no change and writes no audit row, another one is a
    change whose audit row counts the first one's entries."""
    done: dict[str, Any] = {}
    with writer.transaction():
        assert overview.put(writer, UUID(ORG), UUID(USER), ["example-org/a", "example-org/b"], now=FIXED_NOW)
        save = threading.Thread(target=_second_first_save, args=(pool, second, done))
        save.start()
        until_waiting(pool, what="the second first save")
    save.join(10)
    assert not save.is_alive()
    assert done["changed"] is changed
    assert _overview_audits(writer) == audits
    assert overview.setting(writer, ORG) == (second if changed else ["example-org/a", "example-org/b"])


def test_the_list_state_is_none_for_an_organization_whose_setting_feeds_no_list(pool: Any) -> None:
    with pool.connection() as connection:
        assert sync.pending(connection, context(pool, ORG).config, UUID(OTHER_ORG)) is None
        assert sync.pending(connection, context(pool, None).config, UUID(ORG)) is None


def test_the_answer_reads_the_setting_and_the_list_state_in_one_statement(
    pool: Any, writer: psycopg.Connection[Any]
) -> None:
    """Review 2 of #1889: `sync.answer` reads `repos`, `set_at` and `list_pending` in one statement, so a save that
    commits in between cannot pair one setting's list with another's state. Without a row: empty and null; for the
    core organization the state `pending` says; for another organization null."""
    core = context(pool, ORG).config
    with pool.connection() as connection:
        assert sync.answer(connection, core, UUID(ORG)) == {"repos": [], "set_at": None, "list_pending": False}
        assert sync.answer(connection, core, UUID(OTHER_ORG))["list_pending"] is None
    assert sync.sync_repos(context(pool, ORG)) is not None
    set_overview(writer, ORG, ["example-org/one"])
    statements: list[str] = []
    with pool.connection() as connection:
        execute = connection.execute

        def counted(query: Any, *args: Any, **kwargs: Any) -> Any:
            statements.append(str(query))
            return execute(query, *args, **kwargs)

        connection.execute = counted
        found = sync.answer(connection, core, UUID(ORG))
        connection.execute = execute
        assert found["repos"] == ["example-org/one"]
        assert found["set_at"] is not None
        assert found["list_pending"] is True
        assert found["list_pending"] == sync.pending(connection, core, UUID(ORG))
    assert len(statements) == 1
    assert sync.sync_overview(context(pool, ORG)) is not None
    with pool.connection() as connection:
        assert sync.answer(connection, core, UUID(ORG))["list_pending"] is False
        assert sync.answer(connection, context(pool, None).config, UUID(ORG))["list_pending"] is None


def _waiting_for_the_list_lock(connection: psycopg.Connection[Any]) -> bool:
    row = connection.execute(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND objid = %s",
        (sync.LOCK_KEY % 2**32,),
    ).fetchone()
    return row is not None and int(row[0]) > 0


def _until_waiting(pool: Any, what: str) -> None:
    with pool.connection() as probe:
        deadline = time.monotonic() + 10
        while not _waiting_for_the_list_lock(probe):
            assert time.monotonic() < deadline, f"{what} never waited for the lock of the list"
            time.sleep(0.01)


def test_an_overview_pass_beside_another_pass_neither_waits_nor_writes_twice(
    pool: Any, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job takes the lock of the list only with a try: beside another pass (of another hub process) that holds it
    while it writes the same change, a pass ends at once and writes nothing; after that pass's commit the list follows
    the setting and the next pass writes nothing either. A pass that gets the lock asks again under it: one whose
    first question saw the list lag, while another pass committed before the try, writes nothing."""
    assert sync.sync_repos(context(pool, ORG)) is not None
    set_overview(writer, ORG, ["example-org/late"])
    with writer.transaction():
        # the other pass: the lock of the list, the setting and the list, not committed yet
        names = sync._locked_setting(writer, ORG)
        other = sync.write_list(writer, ORG, core_repos.load(), ALIASES, FIXED_NOW, overview_names=names)
        assert other.listed == ("example-org/late",)
        started = time.perf_counter()
        assert sync.sync_overview(context(pool, ORG)) is None
        measured("overview_sync.pass_beside_pass", time.perf_counter() - started)  # judged by that row alone
    assert sync.sync_overview(context(pool, ORG)) is None
    assert writer.execute(
        "SELECT count(*) FROM hub.core_repo WHERE full_name = 'example-org/late' AND unlisted_at IS NULL"
    ).fetchone() == (1,)
    # the second question under the lock: the first one saw the list lag, the other pass committed before the try
    set_overview(writer, ORG, ["example-org/late", "example-org/later"])
    answers = iter([True, False])
    monkeypatch.setattr(sync, "_lags", lambda _connection, _org: next(answers))
    assert sync.sync_overview(context(pool, ORG)) is None
    monkeypatch.undo()
    assert writer.execute("SELECT count(*) FROM hub.core_repo WHERE full_name = 'example-org/later'").fetchone() == (0,)


def test_a_pass_that_waits_for_a_change_of_the_setting_writes_that_change(
    pool: Any, writer: psycopg.Connection[Any]
) -> None:
    """Review 1 of #1516: the job reads the setting under the lock of the list, so a change that commits while the job
    waits for that lock is the one it writes, never the older setting. Since ADR-1191 V51 the save takes no lock; the
    holder here is a pass of the job `pulls.sync_overview` in the save's transaction's place."""
    assert sync.sync_repos(context(pool, ORG)) is not None
    done: dict[str, Any] = {}
    with writer.transaction():
        overview.put(writer, UUID(ORG), UUID(USER), ["example-org/late"], now=FIXED_NOW)
        sync._locked_setting(writer, ORG)
        job = threading.Thread(target=lambda: done.setdefault("result", sync.sync_repos(context(pool, ORG))))
        job.start()
        _until_waiting(pool, "the pass")
    job.join(10)
    assert not job.is_alive()
    assert (done["result"].listed, done["result"].unlisted) == (("example-org/late",), ())
    assert writer.execute(
        "SELECT coordinated, unlisted_at IS NULL FROM hub.core_repo WHERE full_name = 'example-org/late'"
    ).fetchall() == [(False, True)]


def test_a_repository_read_only_for_the_overview_takes_no_part_in_coordination(
    writer: psycopg.Connection[Any],
) -> None:
    write(writer, ["example-org/extra"])
    [(extra,)] = writer.execute("SELECT id FROM hub.core_repo WHERE full_name = 'example-org/extra'").fetchall()
    with writer.transaction():
        # the device's list, the link by operation and by title, the merge obligations, the stages
        assert obligations.core_repos(writer, []) == []
        assert "example-org/extra" not in obligations.core_repos(writer, [UUID(ORG)])
        assert "dfxswiss/agent" in obligations.core_repos(writer, [UUID(ORG)])
        assert obligations.core_repo(writer, UUID(ORG), "Example-Org/Extra") is None
        assert obligations.core_repo(writer, UUID(ORG), "dfxswiss/agent") is not None
        assert not tasks.link_operation(
            writer,
            org_id=UUID(ORG),
            task_id=UUID(USER),
            session_id=UUID(USER),
            operation_id=USER,
            role="created",
            at=FIXED_NOW,
            pull=("example-org/extra", 1),
        )
        assert tasks.link_title(writer, org_id=UUID(ORG), pull=(extra, 1), title="01a2742e - x", now=FIXED_NOW) is None
        assert (
            tasks.link_title(writer, org_id=UUID(ORG), pull=(UUID(USER), 1), title="01a2742e - x", now=FIXED_NOW)
            is None
        )
        stages = {row[2] for row in writer.execute(glance_check._REPOS).fetchall()}
        assert "example-org/extra" not in stages
        assert "dfxswiss/agent" in stages
    assert writer.execute("SELECT count(*) FROM hub.core_pull_task").fetchone() == (0,)
