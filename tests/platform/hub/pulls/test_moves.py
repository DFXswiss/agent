"""The numbers of the moves of a core repository's branches (`agent_hub.pulls.moves`; migrations
`20261231205000_core_base_move` and `20270102043552_core_branch_place_move`; ADR-3826, fourth amendment, point 1, and
fifth amendment), on a real PostgreSQL."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import open_pool
from agent_hub.pulls import handoff, locks, moves
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7
from tests.platform.hub.lock_waits import LIMIT, until_waiting
from tests.platform.hub.pulls.routes.support import Seed

ORG = uuid7()
KEPT = "SELECT name, moved, org_id, moved_at FROM hub.core_base_move WHERE repo_id = %s ORDER BY moved"


def after(number: int) -> moves.Mark:
    """The mark of a repository whose branches have no row."""
    return moves.Mark(number, {})


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Any]:
    opened = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture
def repos(pool: Any) -> tuple[UUID, UUID]:
    seed = Seed(pool, str(ORG), FIXED_NOW)
    return UUID(seed.repo("example-org/core")), UUID(seed.repo("example-org/docs"))


def moved(connection: Any, repo: UUID, name: str) -> None:
    with connection.transaction():
        locks.lock_heads(connection, repo)
        moves.move(connection, repo, ORG, name, FIXED_NOW)


def test_each_move_gets_a_larger_number_than_every_one_before_in_the_repository(
    writer: psycopg.Connection[Any], repos: tuple[UUID, UUID]
) -> None:
    core, docs = repos
    assert moves.newest(writer, core) == after(0)
    for name in ("develop", "release/next", "develop"):
        moved(writer, core, name)
    moved(writer, docs, "develop")
    assert writer.execute(KEPT, (core,)).fetchall() == [
        ("release/next", 2, ORG, FIXED_NOW),
        ("develop", 3, ORG, FIXED_NOW),
    ]
    assert (moves.newest(writer, core), moves.newest(writer, docs)) == (after(3), after(1))


def test_a_name_the_table_does_not_take_gets_no_number(
    writer: psycopg.Connection[Any], repos: tuple[UUID, UUID]
) -> None:
    """255 bytes at most, as the base of a kept pull request; a push of a longer name still keeps its place."""
    core, _docs = repos
    moved(writer, core, "ä" * 128)
    pushed(writer, "ä" * 128, 1)
    assert moves.newest(writer, core) == after(0)
    assert writer.execute("SELECT count(*) FROM hub.core_branch_place").fetchone() == (1,)


def pushed(connection: Any, name: str, seconds: int, *, at: int = 0) -> None:
    """What every hub since `20270101060000_core_branch_place` writes for a push to `name` before anything else."""
    times = {"received": FIXED_NOW + timedelta(seconds=at), "pushed": FIXED_NOW + timedelta(seconds=seconds)}
    connection.execute(handoff.PLACE, {"full_name": "example-org/core", "name": name, "present": True, **times})


def test_the_database_numbers_every_push_whichever_hub_takes_it(
    writer: psycopg.Connection[Any], repos: tuple[UUID, UUID]
) -> None:
    """Review 2 of #4884, finding A: a hub of the version before keeps the place of the branch and gives the push no
    number. The place alone gives it now, also to a push GitHub made before the kept one, which changes no place, and to
    one while the repository is not listed. Red without the trigger `core_branch_place_move`: there was no number."""
    core, docs = repos
    pushed(writer, "develop", 10)
    pushed(writer, "develop", 5, at=1)
    assert writer.execute(KEPT, (core,)).fetchall() == [("develop", 2, ORG, FIXED_NOW + timedelta(seconds=1))]
    writer.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", (FIXED_NOW, core))
    pushed(writer, "main", 20)
    assert moves.since(writer, core, ("develop", "main"), after(2)) == {"main"}
    assert moves.newest(writer, docs) == after(0)


def test_a_head_written_without_a_number_counts_as_a_move(
    writer: psycopg.Connection[Any], pool: Any, repos: tuple[UUID, UUID]
) -> None:
    """Review 2 of #4884, finding A: the reconciliation of a hub of the version before writes another head and no
    number. So does a row the branch gets only after the mark; one that stands still moves nothing. Red while `since`
    compared the numbers alone."""
    core, _docs = repos
    seed = Seed(pool, str(ORG), FIXED_NOW)
    for name, sha in (("develop", "1" * 40), ("main", "2" * 40)):
        seed.branch(str(core), name, head_sha=sha)
    mark = moves.newest(writer, core)
    assert mark == moves.Mark(0, {"develop": "1" * 40, "main": "2" * 40})
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", ("3" * 40,))
    seed.branch(str(core), "staging", head_sha="4" * 40)
    asked = ("develop", "main", "staging", "never")
    assert moves.since(writer, core, asked, mark) == {"develop", "staging"}
    assert moves.since(writer, core, asked, moves.newest(writer, core)) == frozenset()


def test_since_names_the_branches_asked_for_that_moved_after_the_mark(
    writer: psycopg.Connection[Any], repos: tuple[UUID, UUID]
) -> None:
    core, _docs = repos
    for name in ("develop", "main", "staging"):
        moved(writer, core, name)
    assert moves.since(writer, core, ("develop", "main", "never"), after(0)) == {"develop", "main"}
    assert moves.since(writer, core, ("develop", "main"), after(1)) == {"main"}
    assert moves.since(writer, core, ("develop", "main"), after(3)) == frozenset()
    assert moves.since(writer, core, (), after(0)) == frozenset()


def test_a_move_not_yet_committed_when_the_mark_is_noted_counts_as_one_after_it(
    writer: psycopg.Connection[Any], repos: tuple[UUID, UUID], migrated_db: HubDatabase, pool: Any
) -> None:
    """The numbers become visible in their order, since the lock of the heads is held until the commit: a second push
    waits for the first, and the mark noted between them stands below both."""
    core, _docs = repos
    moved(writer, core, "main")

    def second() -> None:
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
            moved(connection, core, "staging")

    thread = threading.Thread(target=second, daemon=True)
    with migrated_db.connect(migrated_db.writer_role) as first:
        locks.lock_heads(first, core)
        moves.move(first, core, ORG, "develop", FIXED_NOW + timedelta(seconds=1))
        mark = moves.newest(writer, core)
        thread.start()
        until_waiting(pool, what="the second push")
        first.commit()
    thread.join(LIMIT)
    assert not thread.is_alive()
    assert mark == after(1)
    assert moves.since(writer, core, ("develop", "main", "staging"), mark) == {"develop", "staging"}
    assert moves.newest(writer, core) == after(3)
