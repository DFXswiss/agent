"""The repositories of the overview setting in the reader's list (ADR-1516 section 2, `agent_hub.pulls.sync`) and the
coordination of A38 that leaves them out, on a real PostgreSQL."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator, Mapping
from datetime import timedelta
from types import MappingProxyType, SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import open_pool
from agent_hub.glance import check as glance_check
from agent_hub.pulls import overview, sync, tasks
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.tasks import obligations
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, HubDatabase

ORG = "01a2742e-0000-7000-8000-0000000000aa"
OTHER_ORG = "01a2742e-0000-7000-8000-0000000000bb"
USER = "01a2742e-0000-7000-8000-0000000000cc"
AGENT = CoreRepo("DFXswiss/Agent", None, ("develop", "staging", "main"), ())
API = CoreRepo(None, "api", ("develop", "main"), ())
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
    docs = CoreRepo("example-org/docs", None, ("main",), ())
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
        CoreRepo("b/x", None, (), ()),
        CoreRepo("a/y", None, (), ()),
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


def test_the_job_and_a_change_of_the_setting_read_the_core_organizations_setting_only(
    pool: Any, writer: psycopg.Connection[Any]
) -> None:
    set_overview(writer, ORG, ["example-org/extra"])
    set_overview(writer, OTHER_ORG, ["example-org/foreign"])
    result = sync.sync_repos(context(pool, ORG))
    assert result is not None
    assert "example-org/extra" in result.listed
    names = {row[0] for row in writer.execute("SELECT full_name FROM hub.core_repo").fetchall()}
    assert "example-org/extra" in names
    assert "example-org/foreign" not in names
    with writer.transaction():
        assert sync.sync_in(writer, context(pool, ORG).config, UUID(OTHER_ORG), FIXED_NOW) is None
        assert sync.sync_in(writer, context(pool, None).config, UUID(ORG), FIXED_NOW) is None
        set_overview(writer, ORG, ["example-org/extra", "example-org/second"])
        again = sync.sync_in(writer, context(pool, ORG).config, UUID(ORG), FIXED_NOW)
    assert again is not None
    assert again.listed == ("example-org/second",)


def _waiting_for_the_list_lock(connection: psycopg.Connection[Any]) -> bool:
    row = connection.execute(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND objid = %s",
        (sync.LOCK_KEY % 2**32,),
    ).fetchone()
    return row is not None and int(row[0]) > 0


def test_a_pass_that_waits_for_a_change_of_the_setting_writes_that_change(
    pool: Any, writer: psycopg.Connection[Any]
) -> None:
    """Review 1 of #1516: the job reads the setting under the lock of the list, so a change that commits while the job
    waits for that lock is the one it writes, never the older setting."""
    assert sync.sync_repos(context(pool, ORG)) is not None
    done: dict[str, Any] = {}
    with writer.transaction():
        overview.put(writer, UUID(ORG), UUID(USER), ["example-org/late"], now=FIXED_NOW)
        assert sync.sync_in(writer, context(pool, ORG).config, UUID(ORG), FIXED_NOW) is not None
        job = threading.Thread(target=lambda: done.setdefault("result", sync.sync_repos(context(pool, ORG))))
        job.start()
        with pool.connection() as probe:
            deadline = time.monotonic() + 10
            while not _waiting_for_the_list_lock(probe):
                assert time.monotonic() < deadline, "the pass never waited for the lock of the list"
                time.sleep(0.01)
    job.join(10)
    assert not job.is_alive()
    assert done["result"].unlisted == ()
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
