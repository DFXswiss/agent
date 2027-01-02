"""MIG-01 for the stored merge state (20261231145500_core_pull_merge_state) and the migrations after it on a filled
table of pull requests: what the rows that were there keep, what a restore keeps, that the counts of
20270101183200_core_pull_count are the ones the job counts, and that the files of 2027 wait for no request."""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.pulls import counts
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7

MERGE_STATE = "20261231145500_core_pull_merge_state"
OPEN_ONLY = "20270101183000_core_pull_merge_state_open"
MIGRATIONS = Path(migrate.__file__).with_name("migrations")
WAITING = {"kind": "fresh_facts", "found": {"code": "facts_waiting", "values": {}}}
FILL = """
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
    updated_at, ci, class, counted, merge_ready, release, read_at, changed_at, written_by)
  SELECT gen_random_uuid(), %(org)s, %(repo)s, n, 'Invented change ' || n, 'someone', false,
    CASE WHEN n %% 4 = 0 THEN 'merged' WHEN n %% 4 = 1 THEN 'closed' ELSE 'open' END, 'develop', 'feature-' || n,
    repeat('a', 40), %(at)s, %(at)s, 'success', CASE WHEN n %% 4 = 2 THEN 'merge_ready' ELSE 'red' END, true,
    n %% 4 = 2, false, %(at)s, %(at)s, 'reconcile'
  FROM generate_series(1, %(rows)s) n
"""
KEPT = (
    "SELECT to_jsonb(p) - ARRAY['decision_hold', 'merge_hold', 'shown_merge_ready', 'shown_class'] FROM hub.core_pull p"
    " ORDER BY p.repo_id, p.number"
)
VERSIONS = "SELECT count(*) FROM hub.row_history WHERE table_name = 'core_pull'"
FIGURES = "SELECT repo_id, " + ", ".join(counts.COLUMNS) + " FROM hub.core_pull_count ORDER BY repo_id NULLS LAST"


def _migrate_before(hub_db: HubDatabase, target: Path, stem: str) -> None:
    """The schema as it was before the migration `stem`."""
    target.mkdir()
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < stem]
    for path in before:
        shutil.copy(path, target / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=target) == (f"applied {len(before)}", 0)


def _fill(writer: psycopg.Connection[Any], org: UUID, rows: int, *, coordinated: bool = True) -> UUID:
    """A listed repository with `rows` pull requests: of four, one merged, one closed, one ready and one red."""
    repo = uuid7()
    writer.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, coordinated)"
        " VALUES (%s, %s, %s, %s, 'ok', 60, %s)",
        (repo, org, f"invented-org/core-{repo.hex[-6:]}", FIXED_NOW, coordinated),
    )
    writer.execute(FILL, {"org": org, "repo": repo, "at": FIXED_NOW - timedelta(days=1), "rows": rows})
    return repo


def _applied(hub_db: HubDatabase) -> None:
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)


def test_the_rows_that_were_there_keep_their_facts_and_get_no_version(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The back-fill changes only the derived columns: no fact of a row, not its `changed_at`, and no version in the
    history, while a change of a fact after it writes one as before."""
    _migrate_before(hub_db, tmp_path / "before", MERGE_STATE)
    org = uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        repo, other = _fill(writer, org, 40), _fill(writer, org, 4, coordinated=False)
        facts = writer.execute(KEPT).fetchall()
        versions = writer.execute(VERSIONS).fetchone()
    _applied(hub_db)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        after = writer.execute(KEPT).fetchall()
        assert [{name: row[0][name] for name in old[0]} for row, old in zip(after, facts, strict=True)] == [
            old[0] for old in facts
        ]
        assert writer.execute(VERSIONS).fetchone() == versions
        shown = (
            "SELECT DISTINCT state, class, decision_hold, merge_hold, shown_merge_ready, shown_class FROM hub.core_pull"
            " WHERE repo_id = %s ORDER BY state, class"
        )
        assert writer.execute(shown, (repo,)).fetchall() == [
            ("closed", "red", None, None, False, "red"),
            ("merged", "red", None, None, False, "red"),
            ("open", "merge_ready", WAITING, WAITING, False, "waiting"),
            ("open", "red", WAITING, None, False, "red"),
        ]
        # a repository the hub does not merge in: its rows are held by nothing
        assert writer.execute(shown, (other,)).fetchall()[2] == ("open", "merge_ready", None, None, True, "merge_ready")
        writer.execute("UPDATE hub.core_pull SET title = 'Another' WHERE repo_id = %s AND number = 2", (repo,))
        assert writer.execute(
            "SELECT old_values FROM hub.row_history WHERE table_name = 'core_pull' ORDER BY changed_at DESC LIMIT 1"
        ).fetchone() == ({"title": "Invented change 2"},)


def test_the_counts_filled_in_are_the_ones_the_job_counts(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The first pass after the upgrade changes no count of what was there, so no page shows another number for it."""
    _migrate_before(hub_db, tmp_path / "before", MERGE_STATE)
    org = uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        _fill(writer, org, 40)
        _fill(writer, org, 12)
        _fill(writer, org, 4, coordinated=False)
    _applied(hub_db)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        filled = writer.execute(FIGURES).fetchall()
        assert len(filled) == 3
        assert filled[2][0] is None
        assert filled[2][1] == 26
        with writer.transaction():
            writer.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            assert counts.store(writer, org, FIXED_NOW, records=True) == []
        assert writer.execute(FIGURES).fetchall() == filled


def test_a_restore_keeps_what_held_the_merge(hub_db: HubDatabase) -> None:
    """A row of a backup arrives with the hold it was exported with, and what a page shows follows from it; a row
    written by the hub itself is not judged yet."""
    _applied(hub_db)
    org = uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        repo = _fill(writer, org, 2)
        row = (
            "SELECT decision_hold, shown_merge_ready, shown_class FROM hub.core_pull WHERE repo_id = %s AND number = %s"
        )
        written = writer.execute(row, (repo, 2)).fetchone()
        assert written is not None
        assert written[0]["found"]["code"] == "new_commit"
        assert written[1:] == (False, "waiting")
        with writer.transaction():
            writer.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
            for number, hold in ((3, None), (4, '{"kind": "freeze", "found": {"code": "frozen", "values": {}}}')):
                writer.execute(
                    "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head,"
                    " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by,"
                    " shown_class, decision_hold) SELECT gen_random_uuid(), org_id, repo_id, %s, title, author, draft,"
                    " state, base, head, head_sha, created_at, updated_at, class, counted, merge_ready, release,"
                    " read_at, written_by, shown_class, %s::jsonb FROM hub.core_pull WHERE repo_id = %s AND number = 2",
                    (number, hold, repo),
                )
        assert writer.execute(row, (repo, 3)).fetchone() == (None, True, "merge_ready")
        held = writer.execute(row, (repo, 4)).fetchone()
        assert held is not None
        assert held[0]["kind"] == "freeze"
        assert held[1:] == (False, "waiting")


def test_the_migrations_after_it_wait_for_no_request(hub_db: HubDatabase, tmp_path: Path) -> None:
    """A request that reads and a delivery that writes a pull request are open while the files of 2027 are applied:
    none of them asks for a lock either of them holds, so none waits behind the upgrade either."""
    _migrate_before(hub_db, tmp_path / "before", OPEN_ONLY)
    org = uuid7()
    with (
        hub_db.connect(hub_db.writer_role) as request,
        hub_db.connect(hub_db.writer_role) as delivery,
        hub_db.connect(hub_db.writer_role, autocommit=True) as writer,
    ):
        repo = _fill(writer, org, 8)
        request.execute("SELECT count(*) FROM hub.core_pull")
        delivery.execute("UPDATE hub.core_pull SET title = 'Another' WHERE repo_id = %s AND number = 2", (repo,))
        ours = tmp_path / "ours"
        shutil.copytree(tmp_path / "before", ours)
        for name in (OPEN_ONLY, "20270101183200_core_pull_count"):
            shutil.copy(MIGRATIONS / f"{name}.sql", ours / f"{name}.sql")
        done = run_migrate(hub_db.migrate_env(), directory=ours, lock_timeout_ms=1000)
        assert done == (f"applied {len(list(ours.glob('*.sql')))}", 0)
        delivery.commit()
        request.commit()
