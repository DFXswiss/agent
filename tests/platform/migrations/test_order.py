"""The order test of ADR-504 section 4: every history production can have ends with the schema of a fresh database.

For the hub and the runner series of this repository the histories (`order.histories`: (a) release after release,
(b) each boundary an inverted pair crosses) are replayed with the series' own loader on a fresh database and compared
with a database that applied every migration at once (`order.snapshot`). A difference, or a migration that fails to
apply in one history, fails the test with the files involved. `released.txt` of the series says which release shipped
which migration; the test needs no git history. The machinery itself is tested on small series of its own.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import psycopg

from agent_cli.pg import create_database, drop_database
from agent_hub.db.migrate import run_migrate
from agent_runner.github.migration_numbers import RELEASED_NAME, Released, parse_released
from agent_runner.store import migrate as runner_migrate
from agent_runner.store.migration_files import FIRST_ID, MigrationFile, load
from tests.platform.hub.backup.support import fresh_database
from tests.platform.migrations import order
from tests.platform.migrations.order import Pair

ROOT = Path(__file__).resolve().parents[3]
HUB = ROOT / "src" / "agent_hub" / "db" / "migrations"
RUNNER = ROOT / "src" / "agent_runner" / "store" / "migrations"
A, B, C = FIRST_ID + 10, FIRST_ID + 20, FIRST_ID + 30


def _write(directory: Path, files: dict[str, str]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8")
    return directory


def _runner_snapshot(admin: str, history: order.History, source: Path, scratch: Path) -> order.Snapshot:
    """A fresh database after `history` with the runner's loader, as a snapshot (with the rows of every table)."""
    name = "t_ord_" + uuid.uuid4().hex[:12]
    dsn = create_database(admin, name)
    try:
        order.apply(history, source, scratch, lambda directory: _runner_migrate(dsn, directory))
        with psycopg.connect(dsn) as connection:
            return order.snapshot(connection, "runner")
    finally:
        drop_database(admin, name)


def _runner_migrate(dsn: str, directory: Path) -> None:
    result = runner_migrate.migrate(dsn, directory)
    assert result.status != "failed", (directory.name, result.line)


# -- the histories -------------------------------------------------------------------------------------------------


def _files(directory: Path) -> list[MigrationFile]:
    return load(directory)


def test_histories_of_a_series_without_ids_are_one_batch_of_the_releases(tmp_path: Path) -> None:
    source = _write(tmp_path / "s", {"0001_a.sql": "", "0002_b.sql": "", "0003_c.sql": ""})
    released = Released({"0001_a": 43, "0002_b": 44}, 44)
    files = _files(source)
    assert order.inverted(files, released) == []
    assert order.histories(files, released) == [
        [["0001_a.sql", "0002_b.sql"], ["0001_a.sql", "0002_b.sql", "0003_c.sql"]]
    ]
    assert order.histories(files, Released()) == [[["0001_a.sql", "0002_b.sql", "0003_c.sql"]]]


def test_histories_cross_every_boundary_of_an_inverted_pair(tmp_path: Path) -> None:
    """`A` was created first but shipped with release 51, after `B` (50); `C` is unreleased. Releases before the first
    ID (49) are one batch."""
    names = {"0001_a.sql": "", f"{A}_late.sql": "", f"{B}_early.sql": "", f"{C}_new.sql": ""}
    source = _write(tmp_path / "s", names)
    released = Released({"0001_a": 49, f"{B}_early": 50, f"{A}_late": 51}, 48)
    files = _files(source)
    assert order.inverted(files, released) == [Pair(f"{B}_early.sql", f"{A}_late.sql")]
    every = sorted(names)
    upto = {
        49: ["0001_a.sql"],
        50: ["0001_a.sql", f"{B}_early.sql"],
        51: ["0001_a.sql", f"{A}_late.sql", f"{B}_early.sql"],
    }
    assert order.histories(files, released) == [
        [upto[49], upto[50], upto[51], every],  # (a): the releases before the first ID are one batch, then each release
        [upto[50], every],  # (b): the boundary the pair crosses
    ]
    # an unreleased file (`A` here) with a smaller ID than a released one (`C`) is inverted
    late = Released({"0001_a": 49, f"{B}_early": 50, f"{C}_new": 50}, 48)
    assert Pair(f"{C}_new.sql", f"{A}_late.sql") in order.inverted(files, late)


# -- the snapshot --------------------------------------------------------------------------------------------------


def test_the_snapshot_ignores_column_positions_and_finds_a_real_difference(
    runner_pg_admin: str, tmp_path: Path
) -> None:
    """Two late `ADD COLUMN` in another order only swap positions - also in the rows of a seeded table: equal. Two
    migrations that each set a default first give another schema in another order: different, named by the
    snapshot."""
    admin = runner_pg_admin
    base = (
        "CREATE TABLE runner.t (id int PRIMARY KEY);\nINSERT INTO runner.t (id) VALUES (1);\n"
        "CREATE POLICY t_all ON runner.t USING (true);\n"  # its roles are a text[]: `_normal` makes a tuple
    )
    source = _write(
        tmp_path / "s",
        {
            "0001_t.sql": base,
            f"{A}_x.sql": "ALTER TABLE runner.t ADD COLUMN x int DEFAULT 1;\n",
            f"{B}_y.sql": "ALTER TABLE runner.t ADD COLUMN y int DEFAULT 2;\n",
        },
    )
    released = Released({"0001_t": 49, f"{B}_y": 50, f"{A}_x": 51}, 48)
    files = _files(source)
    every = sorted(path.name for path in source.glob("*.sql"))
    reference = _runner_snapshot(admin, [every], source, tmp_path / "ref")
    assert reference["rows:t"] == [('{"x": 1, "y": 2, "id": 1}',)]
    for index, history in enumerate(order.histories(files, released)):
        snapshot = _runner_snapshot(admin, history, source, tmp_path / f"h{index}")
        assert order.differences(reference, snapshot) == []
    clash = _write(
        tmp_path / "c",
        {
            "0001_t.sql": base,
            "0002_e.sql": "CREATE TYPE runner.e AS ENUM ('base');\n",
            f"{A}_one.sql": "CREATE TABLE IF NOT EXISTS runner.d (v int DEFAULT 1);\n"
            "ALTER TYPE runner.e ADD VALUE 'one';\n",
            f"{B}_two.sql": "CREATE TABLE IF NOT EXISTS runner.d (v int DEFAULT 2);\n"
            "ALTER TYPE runner.e ADD VALUE 'two';\n",
        },
    )
    swapped = Released({"0001_t": 49, "0002_e": 49, f"{B}_two": 50, f"{A}_one": 51}, 48)
    names = sorted(path.name for path in clash.glob("*.sql"))
    fresh = _runner_snapshot(admin, [names], clash, tmp_path / "cref")
    [_a, history] = order.histories(_files(clash), swapped)
    found = order.differences(fresh, _runner_snapshot(admin, history, clash, tmp_path / "ch"))
    assert any("'d', 'v', 'integer', False, '1'" in line for line in found)
    assert any("'d', 'v', 'integer', False, '2'" in line for line in found)
    # the labels of an enum keep the order their values were added in
    assert any(line.startswith("enum_labels:") and "('base', 'one', 'two')" in line for line in found)
    assert any(line.startswith("enum_labels:") and "('base', 'two', 'one')" in line for line in found)


# -- this repository's series --------------------------------------------------------------------------------------


def _released(directory: Path) -> Released:
    return parse_released((directory / RELEASED_NAME).read_bytes())


def test_every_history_of_the_runner_series_ends_with_the_fresh_schema(runner_pg_admin: str, tmp_path: Path) -> None:
    files = load(RUNNER)
    every = sorted(f"{item.stem}.sql" for item in files)
    reference = _runner_snapshot(runner_pg_admin, [every], RUNNER, tmp_path / "ref")
    for index, history in enumerate(order.histories(files, _released(RUNNER))):
        found = order.differences(reference, _runner_snapshot(runner_pg_admin, history, RUNNER, tmp_path / f"h{index}"))
        assert found == [], (history[:-1], found[:20])


def test_every_history_of_the_hub_series_ends_with_the_fresh_schema(tmp_path: Path) -> None:
    files = load(HUB, outside=True)

    def hub_snapshot(history: order.History, scratch: Path) -> order.Snapshot:
        with fresh_database() as database:

            def migrate(directory: Path) -> None:
                line, code = run_migrate(database.migrate_env(), directory=directory)
                assert code == 0, (directory.name, line)

            order.apply(history, HUB, scratch, migrate)
            roles = {database.owner_role: "<owner>", database.writer_role: "<writer>"}
            with database.admin() as connection:
                return order.snapshot(connection, "hub", roles=roles)

    every = sorted(f"{item.stem}.sql" for item in files)
    reference = hub_snapshot([every], tmp_path / "ref")
    # only the run time of `0083_prompt_steps_by_time` is left out (order.RUN_TIME_COLUMNS), its row is still compared
    assert reference["rows:prompt_steps_by_time"] == [('{"only_row": true}',)]
    for index, history in enumerate(order.histories(files, _released(HUB))):
        found = order.differences(reference, hub_snapshot(history, tmp_path / f"h{index}"))
        assert found == [], (history[:-1], found[:20])
