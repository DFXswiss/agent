"""U-HUB-audit (walk): the organization's audit in bounded steps (`agent_hub.audit.walk`, ADR-1191, V49.PR3723) - every
filter and combination against a reading of the whole table in Python, as an admin and as members, with the bounds so
small that nearly every page ends early; and the index and the number of entries of every statement."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from random import Random
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.audit import walk
from agent_hub.audit.query import (
    COLUMNS,
    HIDDEN,
    SEQ_MAX,
    TARGET_SCAN,
    Window,
    decode_before,
    list_audit,
)
from agent_hub.events import ahead
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.orgs.support import new_id

BASE = 1_000_000
"""The `seq` before the first seeded row: far above the rows the scene writes itself."""
ROWS = 900
ACTIONS = ("operation.accepted", "operation.failed", "read.org.audit", "task.close", "task.rank", "org.merge_freeze")
SEED = (
    "INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id,"
    " on_behalf_of, detail, prev_hash, hash) VALUES (%s, %s, %s, %s, %s, 'ok', %s, %s, %s, %s, %s, %s::jsonb,"
    " repeat('a', 64), repeat('b', 64))"
)
READ = (
    "SELECT seq, at, actor_id, action, org_id, wg_id, task_id, session_id, on_behalf_of, detail ->> 'cause'"
    " FROM hub.audit ORDER BY seq DESC"
)


class Scene:
    """The seeded rows, what each reader may read of them, and the filters to combine."""

    def __init__(self, watch: Watch, owner: psycopg.Connection[Any]) -> None:
        self.watch, self.random = watch, Random(3723)
        shown, hidden = watch.mine.default_wg, watch.hidden
        self.tasks = [watch.session(watch.own, shown), watch.session(watch.own, hidden), (new_id(), new_id())]
        self.now = watch.now().replace(microsecond=0)
        self.people = [watch.admin.id, watch.member.id, new_id()]
        choice, rows = self.random.choice, []
        for n in range(ROWS):
            waited = self.random.randrange(ROWS) if n % 13 == 0 else 0  # a row that waited keeps its old `at`
            action = choice(ACTIONS) if n % 97 else "session.skills"
            task, session = choice(self.tasks) if n % 3 else (None, None)
            agent = session is not None and n % 2 == 0
            rows.append(
                (
                    BASE + n,
                    self.now - timedelta(hours=ROWS - n + waited),
                    session if agent else choice(self.people),
                    "main_agent" if agent else "user",
                    action,
                    watch.mine.id if n % 7 else watch.other.id,
                    choice((shown, shown, hidden, None)) if n % 7 else None,  # also a task's row without its workgroup
                    task,
                    session if n % 5 else None,
                    choice(self.people) if agent else None,
                    json.dumps({"cause": choice(("spread", "drag"))} if action == "task.rank" else {}),
                )
            )
        with owner.cursor() as cursor:
            cursor.executemany(SEED, rows)

    def filters(self) -> dict[str, list[Any]]:
        """The values each filter is asked with: dense, rare and absent ones."""
        named = [UUID(task) for task, _ in self.tasks]
        return {
            "action": [*ACTIONS, "operation", "read", "org", "task", "session", "session.skills", "wg.archive", "nope"],
            "actor": [UUID(person) for person in self.people] + [UUID(self.tasks[0][1]), UUID(new_id())],
            "task": [*named, UUID(new_id())],
            "session": [UUID(session) for _, session in self.tasks] + [UUID(new_id())],
            "wg": [UUID(self.watch.mine.default_wg), UUID(self.watch.hidden), UUID(new_id())],
            "on_behalf_of": [UUID(self.people[1]), UUID(new_id())],
        }

    def windows(self) -> list[Window]:
        """None, one side open, a few hours of a day long ago, several days, and one before every row."""
        old = self.now - timedelta(hours=ROWS // 2)
        return [
            Window(),
            Window(since=old),
            Window(before=old),
            Window(old, old + timedelta(hours=5)),
            Window(old, old + timedelta(days=4)),
            Window(old - timedelta(days=9000), old - timedelta(days=8000)),
        ]

    def expected(
        self, rows: list[tuple[Any, ...]], user: str | None, asked: dict[str, Any], window: Window
    ) -> list[int]:
        """The `seq` of the rows the list answers in all its pages, read off the whole table: `user` None for an
        admin."""
        found = []
        for seq, at, actor, action, org, wg, task, session, person, cause in rows:
            values = {"actor": actor, "task": task, "session": session, "wg": wg, "on_behalf_of": person}
            if org != UUID(self.watch.mine.id) or (action == "task.rank" and cause == "spread"):
                continue
            if user is not None and actor != UUID(user) and wg != UUID(self.watch.mine.default_wg):
                continue
            if any(values[name] != value for name, value in asked.items() if name != "action"):
                continue
            if "action" in asked and action != asked["action"] and not action.startswith(asked["action"] + "."):
                continue
            if (window.since and at < window.since) or (window.before and at >= window.before):
                continue
            found.append(seq)
        return found


def walked(scene: Scene, user: str, asked: dict[str, Any], window: Window, limit: int) -> tuple[list[int], list[int]]:
    """The rows of all pages and the cursors between them."""
    found, cursors, before = list[int](), list[int](), None
    with scene.watch.hub.pool.connection() as connection:
        while True:
            page = list_audit(
                connection,
                UUID(scene.watch.mine.id),
                UUID(user),
                filters=asked,
                before=before,
                limit=limit,
                window=window,
            )
            assert len(page["rows"]) <= limit
            found += [row["seq"] for row in page["rows"]]
            before = page["next_before"]
            if before is None:
                return found, cursors
            cursors.append(decode_before(before))
            assert len(cursors) < 2 or cursors[-1] < cursors[-2]  # every page gets further


@pytest.fixture
def narrow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every bound small and no time for a second step, so nearly every page ends before it is full."""
    bounds = {"PAGE_SECONDS": 0, "ENTRIES": 120, "ROWS": 40, "ROWS_MIN": 5, "RANGE_MIN": 3, "EDGE": 4}
    for name, value in {**bounds, "PLACE": 10, "PLACES": 8}.items():
        monkeypatch.setattr(walk, name, value)


@pytest.mark.usefixtures("narrow")
def test_every_combination_answers_what_the_whole_table_holds(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """Each filter value alone and in every window, and random combinations: the pages together hold exactly the rows,
    each once and in order, a member's cursor names a row the member may read, and an admin's one of the organization
    (the row itself or the place directly above it)."""
    scene = Scene(watch, owner)
    filters, windows = scene.filters(), scene.windows()
    cases: list[tuple[dict[str, Any], Window]] = [({}, window) for window in windows]
    cases += [({name: value}, windows[0]) for name, values in filters.items() for value in values]
    for _ in range(90):
        names = scene.random.sample(sorted(filters), scene.random.choice((1, 2, 2, 3)))
        cases.append(({name: scene.random.choice(filters[name]) for name in names}, scene.random.choice(windows)))
    table = owner.execute(READ).fetchall()
    short = 0
    for asked, window in cases:
        for user in (watch.admin.id, watch.member.id):
            reader = None if user == watch.admin.id else user
            limit = scene.random.choice((1, 7, 30))
            found, cursors = walked(scene, user, asked, window, limit)
            assert found == scene.expected(table, reader, asked, window), (asked, window, reader)
            short += len(cursors) > len(found) // limit
            if reader is None:
                assert _of_the_organization(scene, table, cursors), (asked, window)
            else:
                readable = scene.expected(table, reader, {}, Window())
                own = [row[0] for row in table if row[2] == UUID(reader)]  # own rows elsewhere tell nothing new
                assert set(cursors) <= {*readable, *own, *_spread(scene, table)}, (asked, window)
    assert short > 50, short  # the bounds took hold


@pytest.mark.usefixtures("narrow")
def test_a_page_takes_steps_until_its_time_has_passed(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With time left a page goes on from step to step to its end; without it the same list takes several pages."""
    scene = Scene(watch, owner)
    asked, window = {"on_behalf_of": UUID(watch.member.id)}, Window()
    expected = scene.expected(owner.execute(READ).fetchall(), None, asked, window)
    assert walk.ROWS < len(expected) < 200  # more than one step reads, less than a page holds
    found, cursors = walked(scene, watch.admin.id, asked, window, 200)
    assert found == expected
    assert cursors
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    assert walked(scene, watch.admin.id, asked, window, 200) == (expected, [])


def test_the_first_step_is_small_and_a_task_is_searched_before_the_days(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entries double from step to step up to their bound. A window is looked for by its days first, but with a
    task or a session only after a step of theirs without a row."""
    scene = Scene(watch, owner)
    for name, value in {"FIRST_ENTRIES": 50, "ENTRIES": 200, "PAGE_SECONDS": 60}.items():
        monkeypatch.setattr(walk, name, value)
    steps, scan, jump = list[int | str](), walk.scan_statement, walk.jump_statement

    def scanned(asked: walk.Asked, runs: list[walk.Run], at: int, entries: int) -> tuple[str, dict[str, Any]]:
        steps.append(entries)
        return scan(asked, runs, at, entries)

    def jumped(asked: walk.Asked, at: int) -> tuple[str, dict[str, Any]]:
        steps.append("days")
        return jump(asked, at)

    monkeypatch.setattr(walk, "scan_statement", scanned)
    monkeypatch.setattr(walk, "jump_statement", jumped)
    everything, *_others, before_all = scene.windows()

    def taken(asked: dict[str, Any], window: Window) -> list[int | str]:
        steps.clear()
        walked(scene, watch.admin.id, asked, window, 200)
        return steps.copy()

    assert taken({"actor": UUID(watch.admin.id)}, everything)[:3] == [50, 100, 200]
    task, session = scene.tasks[0]
    assert taken({"task": UUID(task)}, before_all) == [50, "days"]
    assert taken({"session": UUID(session)}, before_all) == [50, "days"]
    assert taken({"actor": UUID(watch.admin.id)}, before_all) == ["days"]


def test_a_step_reads_rows_of_a_few_places_of_the_table() -> None:
    near, far = list(range(5000, 0, -1)), [n * walk.PLACE for n in range(400, 0, -1)]
    assert [walk._reads(found, 201) for found in (near, near[:7], far, [])] == [201, 7, walk.PLACES, 0]
    whole = [(0, 1000, 400, far[-1], far)]
    assert walk._merged(whole, 201) == (far[walk.PLACES - 1], far[: walk.PLACES])


def _spread(scene: Scene, table: list[tuple[Any, ...]]) -> set[int]:
    """The spread rows of moves in the workgroup the member reads: no list answers them (`HIDDEN`), and that one exists
    tells nothing, since every move writes one."""
    shown = UUID(scene.watch.mine.default_wg)
    return {row[0] for row in table if row[3] == "task.rank" and row[9] == "spread" and row[5] == shown}


def _of_the_organization(scene: Scene, table: list[tuple[Any, ...]], cursors: list[int]) -> bool:
    """Whether each cursor is a row of the organization or the place directly above one."""
    own = {row[0] for row in table if row[4] == UUID(scene.watch.mine.id)}
    return all(cursor in own or cursor - 1 in own for cursor in cursors)


@pytest.mark.usefixtures("narrow")
def test_rows_of_another_organization_show_in_no_cursor_of_an_admin(
    watch: Watch, owner: psycopg.Connection[Any]
) -> None:
    """A workgroup, a task, a session, an actor and a person of another organization with many rows there answer page by
    page as an unknown one, with an action and without. A member of both organizations has rows in both: the cursors
    name the asking organization's alone."""
    scene = Scene(watch, owner)
    task, session = watch.session(watch.own, watch.other.default_wg, watch.other)
    actor, person = new_id(), new_id()
    where = (watch.other.id, watch.other.default_wg, task, session, person, "{}")
    rows = [
        (BASE + 2000 + 3 * n, scene.now, watch.member.id if n % 2 else actor, "user", "task.close", *where)
        for n in range(600)
    ]
    with owner.cursor() as cursor:
        cursor.executemany(SEED, rows)
    table = owner.execute(READ).fetchall()
    foreign = {
        "wg": watch.other.default_wg,
        "task": task,
        "session": session,
        "actor": actor,
        "on_behalf_of": person,
    }
    for name, value in foreign.items():
        for more in ({}, {"action": "task.close"}):
            found = walked(scene, watch.admin.id, {name: UUID(value), **more}, Window(), 30)
            assert found[0] == []
            assert found == walked(scene, watch.admin.id, {name: UUID(new_id()), **more}, Window(), 30), (name, more)
            assert _of_the_organization(scene, table, found[1]), (name, more)
    asked = {"actor": UUID(watch.member.id)}
    seqs, cursors = walked(scene, watch.admin.id, asked, Window(), 30)
    assert seqs == scene.expected(table, None, asked, Window())
    assert cursors
    assert _of_the_organization(scene, table, cursors)


@pytest.mark.usefixtures("narrow")
def test_rows_of_a_task_a_member_cannot_read_show_in_no_cursor(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """Refused requests of somebody else named a task the member reads, without its workgroup, more often than a step
    reads: the member's page is found by the readable rows instead, and its cursor names one of them."""
    task, _session = watch.session(watch.own, watch.mine.default_wg)
    values = {"org": watch.mine.id, "task": task, "shown": watch.mine.default_wg}
    owner.execute(
        "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, wg_id, task_id, detail, prev_hash, hash)"
        f" SELECT {BASE} + n, date_trunc('milliseconds', now()), 'user', 'task.close', 'ok', %(org)s::uuid,"
        "  CASE WHEN n <= 60 THEN %(shown)s::uuid END, CASE WHEN n <= 3 OR n > 60 THEN %(task)s::uuid END, '{}',"
        "  repeat('a', 64), repeat('b', 64) FROM generate_series(1, 400) n",
        values,
    )
    with watch.hub.pool.connection() as connection:
        page = list_audit(
            connection,
            UUID(watch.mine.id),
            UUID(watch.member.id),
            filters={"task": UUID(task)},
            before=None,
            limit=10,
            window=Window(),
        )
    assert page["rows"] == []
    assert page["next_before"] is not None
    assert decode_before(page["next_before"]) <= BASE + 60


def test_a_group_of_an_action_is_found_by_its_ranges_unless_it_has_too_many() -> None:
    org = UUID(int=1)
    asked = walk.Asked(org, {"action": "read"}, None, None, [], [])
    few = [(org, f"read.a{n}") for n in range(walk.RANGES)]
    assert [len(run) for run in walk.runs_of(asked, few)] == [1, walk.RANGES]
    assert [len(run) for run in walk.runs_of(asked, [*few, (org, "read.b")])] == [1]
    assert walk.runs_of(asked, []) == [((walk.ORG, org, ""),), ()]


def test_the_occurring_actions_come_from_the_rows(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """Also one the hub no longer writes; an action that only begins alike or lies under another key is none."""
    org, other, wg = UUID(watch.mine.id), UUID(watch.other.id), UUID(watch.hidden)
    rows = [(org, "gone"), (org, "gone.a"), (org, "gone.b"), (org, "gone.b"), (org, "gone_c"), (other, "gone.d")]
    now = watch.now().replace(microsecond=0)
    with owner.cursor() as cursor:
        for n, (where, action) in enumerate(rows):
            values = (BASE + n, now, None, "user", action, where, wg if n == 1 else None, None, None, None, "{}")
            cursor.execute(SEED, values)

    def occurring(kind: walk.Kind, keys: list[UUID], action: str) -> list[tuple[Any, ...]]:
        with watch.hub.pool.connection() as connection:
            rows: list[tuple[Any, ...]] = connection.execute(*walk.occurring_statement(kind, keys, action)).fetchall()
            return rows

    head = BASE + 5
    found = [(head, org, "gone"), (head, org, "gone.a"), (head, org, "gone.b")]
    assert occurring(walk.ORG_ACTION, [org], "gone") == found
    assert occurring(walk.ORG_ACTION, [org], "gone.b") == found[2:]
    assert occurring(walk.ORG_ACTION, [org], "gon") == [(head, None, None)]
    assert occurring(walk.WG_ACTION, [UUID(watch.mine.default_wg), wg], "gone") == [(head, wg, "gone.a")]
    assert occurring(walk.WG_ACTION, [], "gone") == [(head, None, None)]


VOLUME = """
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id, on_behalf_of,
  detail, prev_hash, hash)
SELECT 1000000 + n, %(now)s - (60000 - n) * interval '1 minute', CASE WHEN n %% 3 = 0 THEN %(user)s ELSE %(else)s END,
  'user', CASE WHEN n %% 20000 = 5 THEN 'session.skills' ELSE 'operation.accepted' END, 'ok',
  CASE WHEN n > 50000 THEN %(other)s ELSE %(org)s END, CASE WHEN n %% 2 = 0 THEN %(wg)s END,
  CASE WHEN n %% 4 = 0 THEN %(task)s END, CASE WHEN n %% 4 = 0 THEN %(session)s END,
  CASE WHEN n %% 5 = 0 THEN %(user)s END, '{}'::jsonb, repeat('a', 64), repeat('b', 64)
FROM generate_series(1, 60000) n
"""
"""60,000 rows of 42 days, the newest 10,000 of another organization."""


def scans(found: dict[str, Any]) -> list[tuple[str, int]]:
    """Per scan of `hub.audit` below a plan its index and the entries or rows it read, the filtered ones included."""
    own = []
    if found.get("Relation Name") == "audit":
        removed = found.get("Rows Removed by Filter", 0)
        index = found.get("Index Name", found["Node Type"])
        own = [(index, round((found["Actual Rows"] + removed) * found["Actual Loops"]))]
    return own + [scan for part in found.get("Plans", ()) for scan in scans(part)]


def test_every_statement_reads_its_index_and_no_more_than_its_bound(
    watch: Watch, owner: psycopg.Connection[Any]
) -> None:
    """Before the table has statistics and after, with a plan for the values and with one for all values."""
    org, now = UUID(watch.mine.id), watch.now()
    ids = {name: UUID(new_id()) for name in ("user", "else", "other", "wg", "task", "session")}
    owner.execute("ALTER TABLE hub.audit SET (autovacuum_enabled = false)")
    owner.execute(VOLUME, {**ids, "org": org, "now": now})
    old = now - timedelta(days=30)
    nothing: tuple[list[str], list[Any]] = (["org_id = %s", HIDDEN], [org])
    everything = {"task": ids["task"], "session": ids["session"], "actor": ids["user"], "on_behalf_of": ids["user"]}
    by_org = walk.Asked(org, {**everything, "action": "session"}, old, old + timedelta(hours=9), *nothing)
    by_wg = walk.Asked(org, {"wg": ids["wg"], "action": "session"}, None, None, *nothing)
    by_reader = walk.Asked(org, everything, None, None, *nothing, (ids["else"], frozenset({UUID(new_id())})))
    indexes = {
        "audit_org",
        "audit_org_action",
        "audit_wg",
        "audit_wg_action",
        "audit_task",
        "audit_session",
        "audit_actor",
        "audit_on_behalf_of",
    }

    def explained(prepare: str, statement: tuple[str, Any], mode: str) -> list[tuple[str, int]]:
        with watch.hub.pool.connection() as connection, connection.transaction():
            connection.execute(prepare)
            connection.execute(sql.SQL("SET LOCAL plan_cache_mode = {}").format(sql.Identifier(mode)))
            line = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement[0]}", statement[1], prepare=True)
            plan = line.fetchall()[0][0]
        return scans(plan[0]["Plan"])

    for analyzed in (False, True):
        if analyzed:
            owner.execute("ANALYZE hub.audit")
        for mode in ("force_custom_plan", "force_generic_plan"):
            named = set[str]()
            for asked, by_action, key in ((by_org, walk.ORG_ACTION, org), (by_wg, walk.WG_ACTION, ids["wg"])):
                ranges = [(key, action) for action in ("session", "session.idle", "session.skills")]
                found = explained(walk.PINNED, walk.occurring_statement(by_action, [key], "session"), mode)
                index = f"audit_{by_action.column[:-3]}_action"
                assert {name for name, _read in found} <= {index, "audit_pkey"}, (analyzed, mode, found)
                assert sum(read for _name, read in found) <= 3, (analyzed, mode, found)
                for at in (SEQ_MAX, BASE + 20_000):
                    runs = walk.runs_of(asked, ranges, frozenset(asked.filters))
                    statement = walk.scan_statement(asked, runs, at, walk.ENTRIES)
                    for index, read in explained(walk.PINNED, statement, mode):
                        assert read <= walk.ENTRIES, (analyzed, mode, index, read)
                        named.add(index)
            assert named == indexes, (analyzed, mode)
            for reached, own_index in (("task", "audit_task"), ("session", "audit_session")):
                lowest = walk.low_statement(by_reader, frozenset({reached}), BASE + 20_000, BASE + 40_000)
                lows = explained(walk.PINNED, lowest, mode)
                assert lows == [(own_index, walk.ROWS)], (analyzed, mode, lows)
            below = explained(walk.PINNED, walk.next_statement(by_org, SEQ_MAX), mode)
            assert below == [("audit_org", 1)], (analyzed, mode, below)
            jumped = explained(walk.PINNED, walk.jump_statement(by_org, SEQ_MAX), mode)
            assert {index for index, _read in jumped} == {"audit_org_day"}, (analyzed, mode, jumped)
            assert sum(read for _index, read in jumped) <= 2 * walk.EDGE, (analyzed, mode, jumped)
            rows = walk.rows_statement(by_org, COLUMNS, list(range(BASE + 1, BASE + 1 + walk.ROWS)))
            read_rows = explained(ahead.ON, rows, mode)
            assert [read for _index, read in read_rows] == [walk.ROWS], (analyzed, mode, read_rows)
    assert walk.ROWS == TARGET_SCAN


def test_a_window_names_its_first_and_last_day() -> None:
    """The days a window cuts, in UTC; an end at midnight does not touch the day it names."""

    def cut(since: datetime | None, until: datetime | None) -> list[date]:
        found: list[date] = walk.jump_statement(walk.Asked(UUID(int=1), {}, since, until, [], []), 9)[1]["cut"]
        return found

    def day(number: int) -> datetime:
        return datetime(2026, 12, number, tzinfo=UTC)

    assert cut(day(1), day(3)) == [date(2026, 12, 1), date(2026, 12, 2)]
    assert cut(day(1), None) == [date(2026, 12, 1)]
    assert cut(None, day(3) + timedelta(microseconds=1)) == [date(2026, 12, 3)]
