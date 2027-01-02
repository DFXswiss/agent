"""The repository sync of the core repositories (ADR-1137 section 1, `agent_hub.pulls.sync`), on a real PostgreSQL."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from datetime import timedelta
from types import MappingProxyType, SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import open_pool
from agent_hub.jobs import check_jobs, wakes
from agent_hub.pulls import core_repos, jobs, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.redbranch import told as red_told
from agent_hub.pulls.review_source import HOLD_JOB
from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, HubDatabase

ORG = "01a2742e-0000-7000-8000-0000000000aa"
OTHER_ORG = "01a2742e-0000-7000-8000-0000000000bb"
AGENT = CoreRepo("DFXswiss/Agent", None, ("develop", "staging", "main"))
DOCS = CoreRepo("DFXswiss/docs", None, ("develop", "main"))
API = CoreRepo(None, "api", ("develop", "staging", "main"))
INTERNAL = CoreRepo(None, "internal", ("main",))
SECOND = CoreRepo("Example-Two/App", None, ("develop", "main"), when_reached=True)
NO_ALIASES: Mapping[str, str] = MappingProxyType({})


def write(
    connection: psycopg.Connection[Any],
    entries: tuple[CoreRepo, ...],
    aliases: Mapping[str, str] = NO_ALIASES,
    *,
    at: float = 0.0,
    org: str = ORG,
) -> sync.SyncResult:
    with connection.transaction():
        return sync.write_list(connection, org, entries, aliases, FIXED_NOW + timedelta(seconds=at))


def repos(connection: psycopg.Connection[Any], org: str = ORG) -> list[tuple[Any, ...]]:
    return connection.execute(
        "SELECT full_name, alias, read_error, unlisted_at IS NULL FROM hub.core_repo WHERE org_id = %s"
        " ORDER BY full_name NULLS LAST, alias, listed_at",
        (org,),
    ).fetchall()


def branches(connection: psycopg.Connection[Any], full_name: str) -> list[tuple[str, bool]]:
    return connection.execute(
        "SELECT b.name, b.unlisted_at IS NULL FROM hub.core_branch b JOIN hub.core_repo r ON r.id = b.repo_id"
        " WHERE r.full_name = %s AND r.unlisted_at IS NULL ORDER BY b.name",
        (full_name,),
    ).fetchall()


def branches_of(connection: psycopg.Connection[Any], repo: Any) -> list[tuple[str, Any]]:
    return connection.execute(
        "SELECT name, unlisted_at FROM hub.core_branch WHERE repo_id = %s ORDER BY name", (repo,)
    ).fetchall()


def repo_id(connection: psycopg.Connection[Any], full_name: str) -> Any:
    row = connection.execute("SELECT id FROM hub.core_repo WHERE full_name = %s", (full_name,)).fetchone()
    assert row is not None
    return row[0]


def repo_id_listed(connection: psycopg.Connection[Any], full_name: str) -> Any:
    row = connection.execute(
        "SELECT id FROM hub.core_repo WHERE full_name = %s AND unlisted_at IS NULL", (full_name,)
    ).fetchone()
    assert row is not None
    return row[0]


def history(connection: psycopg.Connection[Any], table: str) -> int:
    row = connection.execute("SELECT count(*) FROM hub.row_history WHERE table_name = %s", (table,)).fetchone()
    assert row is not None
    return int(row[0])


def test_the_first_pass_lists_every_entry_with_its_branches(writer: psycopg.Connection[Any]) -> None:
    result = write(writer, (AGENT, DOCS, API))
    assert result == sync.SyncResult(listed=("dfxswiss/agent", "dfxswiss/docs", "alias:api"), unmapped=("alias:api",))
    assert repos(writer) == [
        ("dfxswiss/agent", None, None, True),
        ("dfxswiss/docs", None, None, True),
        (None, "api", "alias_unmapped", True),
    ]
    assert branches(writer, "dfxswiss/agent") == [("develop", True), ("main", True), ("staging", True)]
    row = writer.execute(
        "SELECT listed_at, reader, github_id, private FROM hub.core_repo WHERE full_name = 'dfxswiss/docs'"
    ).fetchone()
    assert row == (FIXED_NOW, "not_configured", None, None)


def test_a_pass_without_a_change_writes_nothing_and_keeps_no_version(writer: psycopg.Connection[Any]) -> None:
    write(writer, (AGENT, API), {"api": "dfxswiss/invented"})
    assert write(writer, (AGENT, API), {"api": "dfxswiss/invented"}, at=600) == sync.SyncResult()
    assert history(writer, "core_repo") == 0
    assert history(writer, "core_branch") == 0


def test_a_removed_entry_and_branch_are_unlisted_and_listed_again_on_their_rows(
    writer: psycopg.Connection[Any],
) -> None:
    write(writer, (AGENT, DOCS))
    agent, docs = repo_id(writer, "dfxswiss/agent"), repo_id(writer, "dfxswiss/docs")
    shorter = CoreRepo(AGENT.repo, None, ("develop", "main"))
    assert write(writer, (shorter,), at=600) == sync.SyncResult(unlisted=("dfxswiss/docs",))
    assert repos(writer) == [("dfxswiss/agent", None, None, True), ("dfxswiss/docs", None, None, False)]
    assert branches(writer, "dfxswiss/agent") == [("develop", True), ("main", True), ("staging", False)]
    # an unlisted repository's branches are unlisted with it, at the same time
    unlisted_at = FIXED_NOW + timedelta(seconds=600)
    assert branches_of(writer, docs) == [("develop", unlisted_at), ("main", unlisted_at)]
    assert write(writer, (AGENT, DOCS), at=1200) == sync.SyncResult(relisted=("dfxswiss/docs",))
    assert repo_id(writer, "dfxswiss/docs") == docs
    assert repo_id(writer, "dfxswiss/agent") == agent
    assert branches(writer, "dfxswiss/agent") == [("develop", True), ("main", True), ("staging", True)]
    assert branches_of(writer, docs) == [("develop", None), ("main", None)]
    # the hub does not delete (E-66): every overwrite is kept
    assert history(writer, "core_repo") == 2
    assert history(writer, "core_branch") == 6
    listed = writer.execute("SELECT listed_at FROM hub.core_repo WHERE id = %s", (docs,)).fetchone()
    assert listed == (FIXED_NOW + timedelta(seconds=1200),)


def test_an_alias_mapped_later_is_a_new_pair_beside_its_unmapped_row(writer: psycopg.Connection[Any]) -> None:
    write(writer, (API,))
    assert write(writer, (API,), {"api": "dfxswiss/invented"}, at=600) == sync.SyncResult(
        listed=("alias:api",), unlisted=("alias:api",)
    )
    assert repos(writer) == [("dfxswiss/invented", "api", None, True), (None, "api", "alias_unmapped", False)]


def test_an_alias_moved_to_another_repository_gets_a_new_row_and_back_its_old_one(
    writer: psycopg.Connection[Any],
) -> None:
    write(writer, (API,), {"api": "dfxswiss/invented"})
    first = repo_id(writer, "dfxswiss/invented")
    moved = sync.SyncResult(listed=("alias:api",), unlisted=("alias:api",))
    assert write(writer, (API,), {"api": "dfxswiss/invented-two"}, at=600) == moved
    assert repos(writer) == [("dfxswiss/invented", "api", None, False), ("dfxswiss/invented-two", "api", None, True)]
    back = sync.SyncResult(relisted=("alias:api",), unlisted=("alias:api",))
    assert write(writer, (API,), {"api": "dfxswiss/invented"}, at=1200) == back
    assert repo_id(writer, "dfxswiss/invented") == first


def test_an_alias_that_loses_its_mapping_is_kept_unmapped_beside_its_old_row(writer: psycopg.Connection[Any]) -> None:
    write(writer, (API,), {"api": "dfxswiss/invented"})
    result = write(writer, (API,), at=600)
    assert result == sync.SyncResult(listed=("alias:api",), unlisted=("alias:api",), unmapped=("alias:api",))
    assert repos(writer) == [("dfxswiss/invented", "api", None, False), (None, "api", "alias_unmapped", True)]


def test_an_alias_mapped_to_a_repository_another_entry_takes_stays_unmapped(
    writer: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
        result = write(writer, (AGENT, API, INTERNAL), {"api": "dfxswiss/agent", "internal": "dfxswiss/notes"})
        twice = write(writer, (AGENT, API, INTERNAL), {"api": "dfxswiss/notes", "internal": "dfxswiss/notes"}, at=1)
    assert result.unmapped == ("alias:api",)
    assert twice.unmapped == ("alias:internal",)
    assert "maps to a repository another entry takes" in caplog.text
    assert repos(writer) == [
        ("dfxswiss/agent", None, None, True),
        ("dfxswiss/notes", "api", None, True),
        ("dfxswiss/notes", "internal", None, False),
        (None, "api", "alias_unmapped", False),
        (None, "internal", "alias_unmapped", True),
    ]


# The passes that broke the unique index core_repo_listed_name (Review 1 of #1139, defect 4): every one is valid input
# of the sync, which runs at start, so a failure stopped the hub.


def test_two_aliases_swap_their_repositories(writer: psycopg.Connection[Any]) -> None:
    write(writer, (API, INTERNAL), {"api": "dfxswiss/one", "internal": "dfxswiss/two"})
    first = {name: repo_id(writer, name) for name in ("dfxswiss/one", "dfxswiss/two")}
    swapped = write(writer, (API, INTERNAL), {"api": "dfxswiss/two", "internal": "dfxswiss/one"}, at=600)
    assert swapped == sync.SyncResult(listed=("alias:api", "alias:internal"), unlisted=("alias:api", "alias:internal"))
    listed = writer.execute(
        "SELECT alias, full_name FROM hub.core_repo WHERE unlisted_at IS NULL ORDER BY alias"
    ).fetchall()
    assert listed == [("api", "dfxswiss/two"), ("internal", "dfxswiss/one")]
    back = write(writer, (API, INTERNAL), {"api": "dfxswiss/one", "internal": "dfxswiss/two"}, at=1200)
    assert back.relisted == ("alias:api", "alias:internal")
    assert {name: repo_id_listed(writer, name) for name in first} == first


def test_two_aliases_mapped_to_one_repository_keep_one_row(writer: psycopg.Connection[Any]) -> None:
    result = write(writer, (API, INTERNAL), {"api": "dfxswiss/one", "internal": "dfxswiss/one"})
    assert result.unmapped == ("alias:internal",)
    assert repos(writer) == [("dfxswiss/one", "api", None, True), (None, "internal", "alias_unmapped", True)]


def test_a_named_entry_removed_while_an_alias_maps_to_its_repository(writer: psycopg.Connection[Any]) -> None:
    write(writer, (AGENT, API), {"api": "dfxswiss/agent"})
    result = write(writer, (API,), {"api": "dfxswiss/agent"}, at=600)
    assert result == sync.SyncResult(listed=("alias:api",), unlisted=("dfxswiss/agent", "alias:api"))
    listed = writer.execute("SELECT alias, full_name FROM hub.core_repo WHERE unlisted_at IS NULL").fetchall()
    assert listed == [("api", "dfxswiss/agent")]


def test_a_named_entry_added_while_an_alias_maps_to_its_repository(writer: psycopg.Connection[Any]) -> None:
    write(writer, (API,), {"api": "dfxswiss/agent"})
    result = write(writer, (AGENT, API), {"api": "dfxswiss/agent"}, at=600)
    assert result == sync.SyncResult(
        listed=("dfxswiss/agent", "alias:api"), unlisted=("alias:api",), unmapped=("alias:api",)
    )
    listed = writer.execute(
        "SELECT alias, full_name FROM hub.core_repo WHERE unlisted_at IS NULL ORDER BY alias NULLS FIRST"
    ).fetchall()
    assert listed == [(None, "dfxswiss/agent"), ("api", None)]


TASK_LINK = (
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
    " VALUES (gen_random_uuid(), %s, %s, 1, gen_random_uuid(), %s, %s, %s, now())"
)


def test_a_task_link_by_operation_names_role_and_operation_and_one_by_title_neither(
    writer: psycopg.Connection[Any],
) -> None:
    write(writer, (AGENT,))
    repo = repo_id(writer, "dfxswiss/agent")
    operation = "01a2742e-0000-7000-8000-0000000000cc"
    writer.execute(TASK_LINK, (ORG, repo, operation, "created", "operation"))
    writer.execute(TASK_LINK, (ORG, repo, None, None, "title"))
    for operation_id, role, source in (
        (None, "created", "title"),  # a title link with a role
        (operation, None, "title"),  # a title link with an operation
        (None, "created", "operation"),  # an operation link without its operation
        (operation, None, "operation"),  # an operation link without its role
    ):
        with pytest.raises(psycopg.errors.CheckViolation):
            writer.execute(TASK_LINK, (ORG, repo, operation_id, role, source))


def test_the_reader_state_is_one_of_section_2_with_its_details(writer: psycopg.Connection[Any]) -> None:
    write(writer, (AGENT,))
    row = writer.execute("SELECT reader, reader_reset_at, reconcile_seconds FROM hub.core_repo").fetchone()
    assert row == ("not_configured", None, None)
    for state, reset_at, seconds in (
        ("ok", None, 60),
        ("ok", None, 300),
        ("throttled", FIXED_NOW, None),
        ("not_configured", None, None),
    ):
        writer.execute(
            "UPDATE hub.core_repo SET reader = %s, reader_reset_at = %s, reconcile_seconds = %s",
            (state, reset_at, seconds),
        )
    for state, reset_at, seconds in (
        ("reading", None, None),  # no state of section 2
        ("ok", None, None),  # ok without its interval
        ("ok", None, 120),  # an interval section 3 does not know
        ("ok", FIXED_NOW, 60),  # a reset time only throttled has
        ("throttled", None, None),  # throttled without its reset time
        ("throttled", FIXED_NOW, 300),
        ("not_configured", FIXED_NOW, None),
        ("not_configured", None, 60),
    ):
        with pytest.raises(psycopg.errors.CheckViolation):
            writer.execute(
                "UPDATE hub.core_repo SET reader = %s, reader_reset_at = %s, reconcile_seconds = %s",
                (state, reset_at, seconds),
            )


def reach(connection: psycopg.Connection[Any], *names: str, org: str = ORG) -> None:
    """What the App of `org` reaches as GitHub last answered, as the job `pulls.linked` keeps it."""
    connection.execute(
        "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, %s)"
        " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos",
        (org, list(names), FIXED_NOW),
    )


def test_an_entry_that_waits_for_the_app_is_listed_while_the_app_reaches_it(
    writer: psycopg.Connection[Any],
) -> None:
    """ADR-2869: before the App is installed there, nothing of a core repository holds for it."""
    assert write(writer, (AGENT, SECOND)).listed == ("dfxswiss/agent",)
    reach(writer, "example-two/app", org=OTHER_ORG)  # the App of another organization is no reach of this one
    assert write(writer, (AGENT, SECOND), at=1) == sync.SyncResult()
    reach(writer, "dfxswiss/agent", "example-two/app")
    assert write(writer, (AGENT, SECOND), at=2).listed == ("example-two/app",)
    assert branches(writer, "example-two/app") == [("develop", True), ("main", True)]
    row = repo_id_listed(writer, "example-two/app")
    reach(writer, "dfxswiss/agent")
    assert write(writer, (AGENT, SECOND), at=3).unlisted == ("example-two/app",)
    reach(writer, "example-two/app")  # an entry without the key stays listed, whatever the App reaches
    assert write(writer, (AGENT, SECOND), at=4) == sync.SyncResult(relisted=("example-two/app",))
    assert repo_id_listed(writer, "example-two/app") == row


def test_a_failed_ask_unlists_no_entry_that_the_app_reached(writer: psycopg.Connection[Any]) -> None:
    reach(writer, "example-two/app")
    write(writer, (SECOND,))
    writer.execute("UPDATE hub.installation_reach SET failed_at = %s", (FIXED_NOW + timedelta(hours=9),))
    assert write(writer, (SECOND,), at=36000) == sync.SyncResult()


def test_the_overview_setting_may_name_an_entry_until_the_app_reaches_it(
    writer: psycopg.Connection[Any],
) -> None:
    def coordinated() -> list[tuple[Any, ...]]:
        with writer.transaction():
            sync.write_list(writer, ORG, (SECOND,), NO_ALIASES, FIXED_NOW, overview_names=["Example-Two/App"])
        return writer.execute("SELECT full_name, coordinated FROM hub.core_repo WHERE unlisted_at IS NULL").fetchall()

    assert coordinated() == [("example-two/app", False)]
    reach(writer, "example-two/app")
    assert coordinated() == [("example-two/app", True)]


def test_each_organization_has_its_own_rows(writer: psycopg.Connection[Any]) -> None:
    write(writer, (AGENT,))
    write(writer, (DOCS,), org=OTHER_ORG)
    assert repos(writer) == [("dfxswiss/agent", None, None, True)]
    assert repos(writer, OTHER_ORG) == [("dfxswiss/docs", None, None, True)]


def test_the_writer_cannot_delete_and_the_database_keeps_an_alias_error_consistent(
    writer: psycopg.Connection[Any],
) -> None:
    write(writer, (AGENT,))
    # Not hub.core_check: a run whose key changed leaves its old row, and hub.row_history keeps that one (ADR-3794).
    for table in ("core_repo", "core_branch", "core_pull", "core_review"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute(f"DELETE FROM hub.{table}")
    with pytest.raises(psycopg.errors.CheckViolation):
        writer.execute("UPDATE hub.core_repo SET read_error = 'alias_unmapped'")
    with pytest.raises(psycopg.errors.CheckViolation):
        writer.execute(
            "INSERT INTO hub.core_repo (id, org_id, alias, listed_at) VALUES (gen_random_uuid(), %s, 'api', now())",
            (ORG,),
        )


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Any]:
    opened = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    try:
        yield opened
    finally:
        opened.close()


def context(pool: Any, org: str | None, aliases: Mapping[str, str] = NO_ALIASES) -> Any:
    config = SimpleNamespace(core_repos_org=org, core_repo_aliases=aliases)
    return SimpleNamespace(pool=pool, clock=FixedClock(), config=config)


def test_the_job_writes_the_shipped_file_and_logs_what_changed(
    pool: Any, writer: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture
) -> None:
    shipped = core_repos.load()
    reach(writer, *(entry.key for entry in shipped if entry.when_reached))
    with caplog.at_level(logging.INFO, logger="agent_hub.pulls"):
        result = sync.sync_repos(context(pool, ORG, {"api": "dfxswiss/invented"}))
    assert result is not None
    assert result.listed == tuple(entry.key for entry in shipped)
    assert result.unmapped == ("alias:internal",)
    assert f"pulls.sync listed={len(shipped)} relisted=0 unlisted=0" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="agent_hub.pulls"):
        assert sync.sync_repos(context(pool, ORG, {"api": "dfxswiss/invented"})) == sync.SyncResult(
            unmapped=("alias:internal",)
        )
    assert "pulls.sync listed" not in caplog.text
    count = writer.execute("SELECT count(*) FROM hub.core_repo WHERE unlisted_at IS NULL").fetchone()
    assert count == (len(shipped),)


def test_the_job_announces_the_repositories_whose_listed_branches_changed_after_its_commit(
    pool: Any, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """For the job of the red branches (ADR-4679); another connection sees the list when it is told."""
    told: list[tuple[set[str], int]] = []

    def announce(repos: Any, *, lists: bool = False) -> None:
        assert lists  # a branch new in the list may hold lists nobody read yet
        names = writer.execute("SELECT full_name FROM hub.core_repo WHERE id = ANY(%s)", (list(repos),)).fetchall()
        count = writer.execute("SELECT count(*) FROM hub.core_branch WHERE unlisted_at IS NULL").fetchone()
        assert count is not None
        told.append(({name for (name,) in names}, count[0]))

    monkeypatch.setattr(red_told, "announce", announce)
    one, two, bare = CoreRepo("x/one", None, ("develop", "main")), CoreRepo("x/two", None, ("main",)), "x/bare"
    passes = [
        ((one, two, CoreRepo(bare, None, ())), ({"x/one", "x/two"}, 3)),
        ((one, two, CoreRepo(bare, None, ())), (set(), 3)),
        ((CoreRepo("x/one", None, ("main",)), two), ({"x/one"}, 2)),
        ((one,), ({"x/one", "x/two"}, 2)),
        ((one, two), ({"x/two"}, 3)),
    ]
    for entries, expected in passes:
        monkeypatch.setattr(core_repos, "load", lambda entries=entries: entries)
        sync.sync_repos(context(pool, ORG))
        assert told.pop() == expected
    assert told == []


def test_a_changed_list_begins_the_job_of_the_merge_holds_and_an_unchanged_one_nothing(
    pool: Any, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: the list says in which repositories the hub merges (`coordinated`), so what holds a merge there
    follows. Red before: a repository that became one of them, or was none any more, woke nothing."""
    for names, entries, expected in (
        (["x/one"], (), 1),  # listed for the setting alone
        (["x/one"], (), 0),
        (["x/one"], (CoreRepo("x/one", None, ()),), 1),  # the hub merges in it now
        ([], (CoreRepo("x/one", None, ()),), 0),
        ([], (), 1),
    ):
        monkeypatch.setattr(core_repos, "load", lambda entries=entries: entries)
        monkeypatch.setattr(sync, "_locked_setting", lambda *_args, names=names: names)
        before = wakes(HOLD_JOB)
        sync.sync_repos(context(pool, ORG))
        assert wakes(HOLD_JOB) - before == expected, (names, entries)


def test_the_job_writes_nothing_without_the_organization(pool: Any, writer: psycopg.Connection[Any]) -> None:
    assert sync.sync_repos(context(pool, None)) is None
    assert writer.execute("SELECT count(*) FROM hub.core_repo").fetchone() == (0,)


def test_the_job_is_registered_to_run_at_start_and_every_ten_minutes() -> None:
    [job] = [job for job in check_jobs(concat_sequences(JOBS)) if job.name == "pulls.sync_repos"]
    assert job is jobs.JOBS[0]
    assert job.at_start
    assert job.interval_seconds == job.initial_delay_seconds == 600.0
    assert job.run is sync.sync_repos


def test_the_overview_job_is_registered_to_run_every_second() -> None:
    """ADR-1191 V51: the list follows a save of the overview setting within a second, written by this job."""
    [job] = [job for job in check_jobs(concat_sequences(JOBS)) if job.name == "pulls.sync_overview"]
    # the job of the package's own list, found by its name (its place in the list is no property of it)
    [registered] = [found for found in jobs.JOBS if found.name == "pulls.sync_overview"]
    assert job is registered
    assert not job.at_start
    assert job.interval_seconds == job.initial_delay_seconds == 1.0
    assert job.run is sync.sync_overview


def test_new_ids_are_uuid7_of_the_hub_clock() -> None:
    first = sync.new_id(FIXED_NOW)
    assert first[14] == "7"
    assert first != sync.new_id(FIXED_NOW)
