"""Every route of `agent_hub.audit.readwait.ROUTES` and the check of `hub.audit_read_wait` agree (ADR-1191): the table
admits the write log row of each of them, so no request of one of them fails on the check while another transaction
holds the global audit lock; and the first write log row of a work start and of a placed test run's report and cancel
waits for its place instead of making the request wait (V23 and V66 of docs/platform/hub-call-inventory/, migration
`20261226103900_audit_wait_work_start`), as does that of a search of a list (migration
`20261230061049_audit_wait_list_search`), of a CI controller's question about its creations (migration
`20261231083000_ci_creation`) and of a device's report of its sign-ins (migration
`20270102113500_audit_wait_sign_in_places`). The newest version of the check also admits the rows of the two routes of
a merge release (migration `20261231233800_merge_after_stored`), and then that of a device's outbox push and of its ask
for the answer of one (migration `20270102191500_audit_wait_outbox`).

Every migration that widens the check writes it anew as a whole, so one built from an older version drops what the
migrations between them added, and a request then fails on the check while the lock is held. So each version of the
check, read from the migrations themselves, is compared with the one before it (`_versions`, `_admitted`): a later
migration is compared without a change here."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise

import psycopg
import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow
from agent_hub.audit.generic_routes import GENERIC
from agent_hub.crypto.encoding import format_time
from agent_hub.db.migrate import compose, load_migrations
from agent_hub.http.readlog import ReadLog
from tests.platform.hub.audit import test_readwait_timing
from tests.platform.hub.audit_api.test_verify_timing import assert_bounded_status_plan
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.core.test_read_log import stored
from tests.platform.hub.core.test_read_log_wait import (
    Pool,
    all_placed,
    audit_lock_held,
    status,
    waiting_rows,
    write_row,
)

CHECK = "audit_read_wait_action_check"
_CREATED = re.compile(r"CREATE TABLE hub\.audit_read_wait \(.*?\baction +text +NOT NULL CHECK \((.*?)\),\n", re.DOTALL)
"""The check of the column as the table was created with it, which PostgreSQL named `CHECK`."""
_ADDED = re.compile(rf"ADD CONSTRAINT {CHECK}\s+CHECK \((.*?)\)(?: NOT VALID)?;", re.DOTALL)
_COMMENT = re.compile(r"--[^\n]*")
_LITERAL = re.compile(r"'([^']*)'")
Row = tuple[str, str, str]
"""A waiting row as the check sees it: its action, and the method and route of its detail."""


def _versions() -> list[tuple[str, str]]:
    """Every version of the check in the order of the migrations, each with the stem of its migration. A migration that
    names the check in a form not read here fails the test instead of being passed over."""
    found: list[tuple[str, str]] = []
    for migration in load_migrations():
        text = _COMMENT.sub("", compose(migration, "d", "w").as_string(None))
        checks = _CREATED.findall(text) + _ADDED.findall(text)
        assert len(checks) == (CHECK in text or "CREATE TABLE hub.audit_read_wait " in text), migration.stem
        found += [(migration.stem, check) for check in checks]
    return found


def _candidates(checks: list[str]) -> list[Row]:
    """Every action any of the checks names, alone and with every method and route any of them names; a pattern
    (`read.%`) stands for one action of its form."""
    literals = {literal.replace("%", "x") for check in checks for literal in _LITERAL.findall(check)}
    routes = sorted(literal for literal in literals if literal.startswith("/"))
    methods = sorted(literal for literal in literals if literal.isupper())
    actions = sorted(literals - {*routes, *methods, "method", "route"})
    return [
        (action, method, route)
        for action in actions
        for method, route in [("", ""), *((method, route) for method in methods for route in routes)]
    ]


def _admitted(connection: psycopg.Connection[tuple[object, ...]], check: str, rows: list[Row]) -> set[Row]:
    """The rows of `rows` the check admits, judged by PostgreSQL (a check that is null admits the row)."""
    judged = connection.execute(
        (
            "SELECT action, method, route FROM (SELECT action, method, route,"
            " jsonb_build_object('method', method, 'route', route) AS detail"
            " FROM unnest(%s::text[], %s::text[], %s::text[]) AS given(action, method, route)) AS waiting"
            f" WHERE ({check.replace('%', '%%')}) IS NOT FALSE"
        ).encode(),
        ([row[0] for row in rows], [row[1] for row in rows], [row[2] for row in rows]),
    ).fetchall()
    return {(str(action), str(method), str(route)) for action, method, route in judged}


def test_no_migration_drops_a_value_the_check_admitted_before_it(hub_pool: Pool) -> None:
    versions = _versions()
    assert len(versions) > 1
    rows = _candidates([check for _stem, check in versions])
    with hub_pool.connection() as connection:
        admitted = [(stem, _admitted(connection, check, rows)) for stem, check in versions]
        [(definition,)] = connection.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conrelid = 'hub.audit_read_wait'::regclass AND conname = %s",
            (CHECK,),
        ).fetchall()
        inside = re.fullmatch(r"CHECK \((.*)\)(?: NOT VALID)?", str(definition), re.DOTALL)
        assert inside is not None, definition
        # the versions read from the files end at the check the migrated table has
        assert _admitted(connection, inside[1], rows) == admitted[-1][1]
    dropped = {stem: sorted(before - after) for (_, before), (stem, after) in pairwise(admitted) if before - after}
    assert dropped == {}, "a migration drops rows the check before it admitted: build it from the newest version"


def test_a_check_built_from_an_older_version_is_found(hub_pool: Pool) -> None:
    """The comparison above sees a dropped action and a dropped route: the newest check without one of its literals
    admits less, whichever it is."""
    _stem, newest = _versions()[-1]
    rows = _candidates([newest])
    dropped = [literal for literal in _LITERAL.findall(newest) if literal not in ("method", "route", "POST", "PUT")]
    with hub_pool.connection() as connection:
        full = _admitted(connection, newest, rows)
        for literal in dropped:
            less = _admitted(connection, newest.replace(f"'{literal}'", "'none'"), rows)
            assert less < full, literal


@pytest.mark.parametrize("action", readwait.WRITE_LOG)
def test_the_table_admits_the_write_log_row_of_every_route_that_waits(hub_pool: Pool, action: str) -> None:
    with hub_pool.connection() as connection:
        for method, route in readwait.ROUTES:
            readwait.store(connection, write_row(method=method, route=route, action=action))
    assert [row[1] for row in waiting_rows(hub_pool)] == [action] * len(readwait.ROUTES)


@pytest.mark.parametrize(
    ("method", "route"),
    [
        ("PUT", "/v1/device/work-start"),  # the same template, another method
        ("PUT", "/v1/device/run-placements/report"),
        ("POST", "/v1/device/run-placements"),
        ("POST", "/v1/device/run-placements/report/other"),
        ("PUT", "/v1/me/step-confirmations/search"),  # beside a search of a list
        ("POST", "/v1/me/step-confirmations"),
    ],
)
def test_the_table_refuses_the_write_log_row_beside_the_work_starts_routes(
    hub_pool: Pool, method: str, route: str
) -> None:
    assert (method, route) not in readwait.ROUTES
    with (
        hub_pool.connection() as connection,
        pytest.raises(psycopg.errors.CheckViolation),
        connection.transaction(),
    ):
        readwait.store(connection, write_row(method=method, route=route))


@pytest.mark.parametrize("action", readwait.WRITE_LOG)
@pytest.mark.parametrize(
    ("method", "route"),
    [
        *readwait.WORK_START_ROUTES,
        *readwait.SEARCH_ROUTES,
        readwait.CI_REPORTS_ROUTE,
        readwait.SIGN_IN_PLACES_ROUTE,
        *readwait.OUTBOX_ROUTES,
    ],
)
def test_the_first_write_log_row_of_a_work_start_a_placed_run_or_a_search_waits_durably_and_is_chained(
    hub_pool: Pool, method: str, route: str, action: str
) -> None:
    """While the lock is held the first row of the key is committed before `admit` returns (the answer waits for
    `admit`); the next sweep appends it once, unchanged, and the chain verifies."""
    assert (method, route) in GENERIC  # the pipeline's row is the only audit row of a success
    row = write_row(method=method, route=route, action=action)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(ReadLog(hub_pool).admit, row).result(timeout=10)  # a regression waits for the lock here
        [(_ident, stored_action, chained_seq)] = waiting_rows(hub_pool)
        assert (stored_action, chained_seq) == (action, None)
    assert stored(hub_pool) == []
    assert ReadLog(hub_pool).flush() == 0  # another process's sweep appends the row; no repeat to write
    [found] = stored(hub_pool)
    assert (found.row.action, dict(found.row.detail)) == (action, dict(row.detail))
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}
    all_placed(hub_pool)


def test_the_passes_read_the_waiting_rows_alone_a_batch_at_a_time(
    hub_pool: Pool, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Beside 20,000 chained rows, which the table keeps (E-66), every statement of a pass and of the status finds the
    waiting rows by an index. A pass appends at most `readwait.BATCH` of them, in the order of their `id`, and the next
    one goes on behind it until none waits. `chained` then finds the place of every row that waited, more than one
    statement asks for, and the next read that is stored waits again."""
    waiting = readwait.FOUND_BATCH + 50
    for name, value in {"ROWS": 20_000, "CHAINED": 20_000, "WAITING": waiting}.items():
        monkeypatch.setattr(test_readwait_timing, name, value)
    test_readwait_timing._seed(hub_pool)
    with migrated_db.admin() as admin:
        admin.execute("VACUUM (ANALYZE) hub.audit, hub.audit_read_wait")
    every = readwait._params(readwait.BATCH, readwait.UNBOUNDED)
    with hub_pool.connection() as connection:
        for name, query, params in (
            ("_WAITING", readwait._WAITING, every),
            ("_OPEN", readwait._OPEN, every),
            ("_NEWEST", readwait._NEWEST, None),
            ("_STATUS", readwait._STATUS, (readwait.STATUS_LIMIT + 1,)),
        ):
            plan = test_readwait_timing._plan(connection, query, params)
            assert "Seq Scan" not in plan, (name, plan)
            # the partial index, or the unique index of `chained_seq`, as the planner chooses
            assert "audit_read_wait_open" in plan or "Index Cond: (chained_seq IS NULL)" in plan, (name, plan)
            if name == "_STATUS":
                assert_bounded_status_plan(plan)
        assert readwait.status(connection)["waiting"] == waiting
        assert len(connection.execute(readwait._OPEN, every).fetchall()) == readwait.BATCH
        rows = connection.execute("SELECT id FROM hub.audit_read_wait WHERE chained_seq IS NULL ORDER BY id").fetchall()
    waited = [int(ident) for (ident,) in rows]
    passes = [readwait.chain(hub_pool) for _index in range(7)]
    assert [len(done) for done in passes] == [*[readwait.BATCH] * 5, 50, 0]
    placed = [place for done in passes for place in sorted(done.items())]
    assert [ident for ident, _seq in placed] == waited
    assert placed == sorted(placed, key=lambda place: place[1])  # the chain keeps the order of the waiting rows
    assert readwait.chained(hub_pool, waited) == dict(placed)
    with hub_pool.connection() as connection:
        assert readwait.status(connection) == {"waiting": 0, "more": False, "oldest_at": None}
        assert connection.execute("SELECT max(seq) FROM hub.audit").fetchone() == (placed[-1][1],)
    row = AuditRow(at=FIXED_NOW, actor_kind="hub", action="read.me", result="ok")
    test_readwait_timing._store(hub_pool, row)
    with hub_pool.connection() as connection:
        assert readwait.status(connection) == {"waiting": 1, "more": False, "oldest_at": format_time(FIXED_NOW)}
