"""U-HUB-audit (walk): the organization's audit in bounded steps (`agent_hub.audit.walk`, ADR-1191, V49.PR3723) - every
filter and combination against a reading of the whole table in Python, as an admin and as members, with the bounds so
small that nearly every page ends early; the same pages with and without rows the reader may not read; a member of many
workgroups; and the index and the number of entries of every statement."""

from __future__ import annotations

import functools
import json
from collections.abc import Iterable
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from random import Random
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.audit import bound, query, walk
from agent_hub.audit.query import (
    COLUMNS,
    HIDDEN,
    SEQ_MAX,
    TARGET_SCAN,
    Window,
    decode_before,
    decode_place,
)
from agent_hub.audit.search import LARGEST, Search, digest
from agent_hub.crypto.encoding import b64u_encode, canonical
from agent_hub.events import ahead, paging
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.orgs.support import new_id

KEY = bytes(range(32))
"""The key of the bounds of a search (`agent_hub.audit.bound`)."""
list_audit = functools.partial(query.list_audit, key=KEY)
BASE = 1_000_000
"""The `seq` before the first seeded row: far above the rows the scene writes itself."""
ROWS = 900
ACTIONS = ("operation.accepted", "operation.failed", "read.org.audit", "task.close", "task.rank", "org.merge_freeze")
SEED = (
    "INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id,"
    " on_behalf_of, target_id, detail, prev_hash, hash) VALUES (%s, %s, %s, %s, %s, 'ok', %s, %s, %s, %s, %s, %s,"
    " %s::jsonb, repeat('a', 64), repeat('b', 64))"
)
READ = (
    "SELECT seq, at, actor_id, action, org_id, wg_id, task_id, session_id, on_behalf_of, detail ->> 'cause', target_id"
    " FROM hub.audit ORDER BY seq DESC"
)
FOLD = "SELECT hub.audit_count_fold(2147483647)"
"""Counts every row (`agent_hub.audit.counts`), so a member's window is looked up in the counts."""


class Scene:
    """The seeded rows, what each reader may read of them, and the filters to combine."""

    def __init__(self, watch: Watch, owner: psycopg.Connection[Any]) -> None:
        self.watch, self.random = watch, Random(3723)
        shown, hidden = watch.mine.default_wg, watch.hidden
        self.readable = {UUID(shown)}
        self.tasks = [watch.session(watch.own, shown), watch.session(watch.own, hidden), (new_id(), new_id())]
        self.now = watch.now().replace(microsecond=0)
        self.people = [watch.admin.id, watch.member.id, new_id()]
        self.targets = [new_id(), "a target of few rows"]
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
                    self.targets[1] if n % 41 == 0 else choice((self.targets[0], None)),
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
            "target": [*self.targets, "no such target"],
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
        for seq, at, actor, action, org, wg, task, session, person, cause, target in rows:
            values = {"actor": actor, "task": task, "session": session, "wg": wg, "on_behalf_of": person}
            values["target"] = target
            if org != UUID(self.watch.mine.id) or (action == "task.rank" and cause == "spread"):
                continue
            if user is not None and actor != UUID(user) and wg not in self.readable:
                continue
            if any(values[name] != value for name, value in asked.items() if name != "action"):
                continue
            if "action" in asked and action != asked["action"] and not action.startswith(asked["action"] + "."):
                continue
            if (window.since and at < window.since) or (window.before and at >= window.before):
                continue
            found.append(seq)
        return found


def walked(
    scene: Scene,
    user: str,
    asked: dict[str, Any],
    window: Window,
    limit: int,
    *,
    totals: list[int | None] | None = None,
    searches: list[int] | None = None,
    sort: str | None = None,
) -> tuple[list[int], list[int]]:
    """The rows of all pages and the places the cursors between them name (`placed`); with `totals` the first page is a
    task's with its `total`, which is added there; `searches` gets the places each cursor of a search of many workgroups
    names."""
    found, cursors, before, last = list[int](), list[int](), None, (SEQ_MAX + 1, 0)
    with scene.watch.hub.pool.connection() as connection:
        while True:
            counted_task = totals is not None and before is None
            with connection.transaction():
                page = list_audit(
                    connection,
                    UUID(scene.watch.mine.id),
                    UUID(user),
                    filters=asked,
                    before=before,
                    limit=limit,
                    window=window,
                    counted_task=counted_task,
                    sort=sort,
                )
            if totals is not None and counted_task:
                totals.append(page.get("total"))
            assert len(page["rows"]) <= limit
            found += [row["seq"] for row in page["rows"]]
            before = page["next_before"]
            if before is None:
                return found, cursors
            assert len(before) <= paging.CURSOR_MAX
            reached, searched = decode_place(before, view=query.org_view(sort, asked, window))
            cursors.append(reached)
            place = (reached, 0 if searched is None else searched.searched)
            assert reached < last[0] or (reached == last[0] and place[1] > last[1])  # every page gets further
            last = place
            if searches is not None and searched is not None:
                searches += [searched.floor, *(newest for _number, newest in searched.best)]


def placed(found: Iterable[int], sort: str | None) -> set[int]:
    """The places of rows as a cursor names them: their `seq`, oldest first their distance to the largest one."""
    return {SEQ_MAX - seq if sort == "oldest" else seq for seq in found}


def ordered(found: list[int], sort: str | None) -> list[int]:
    """Rows newest first in the order `sort`."""
    return found[::-1] if sort == "oldest" else found


@pytest.fixture
def narrow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every bound small and no time for a second step, so nearly every page ends before it is full."""
    bounds = {"PAGE_SECONDS": 0, "ENTRIES": 120, "ROWS": 40, "ROWS_MIN": 5, "EDGE": 4}
    for name, value in {**bounds, "PLACE": 10, "PLACES": 8, "DAYS": 3, "FINE": 1, "PARTS": 40}.items():
        monkeypatch.setattr(walk, name, value)
    for name, value in {"TARGET_SCAN": 40, "TASK_MAX": 20, "HISTORY_SCAN": 25, "HISTORY_MAX": 15}.items():
        monkeypatch.setattr(query, name, value)


@pytest.mark.usefixtures("narrow")
@pytest.mark.parametrize("counted", [False, True])
@pytest.mark.parametrize("sort", [None, "oldest"])
def test_every_combination_answers_what_the_whole_table_holds(
    watch: Watch, owner: psycopg.Connection[Any], counted: bool, sort: str | None
) -> None:
    """Each filter value alone and in every window, and random combinations: the pages together hold exactly the rows,
    each once and in order, a member's cursor names a row the member may read, and an admin's one of the organization
    (the row itself or the place directly above it). The same oldest first, which `target` does not combine with."""
    scene = Scene(watch, owner)
    if counted:
        owner.execute(FOLD)
    filters, windows = scene.filters(), scene.windows()
    if sort is not None:
        del filters["target"]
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
            found, cursors = walked(scene, user, asked, window, limit, sort=sort)
            assert found == ordered(scene.expected(table, reader, asked, window), sort), (asked, window, reader)
            short += len(cursors) > len(found) // limit
            if reader is None:
                assert _of_the_organization(scene, table, cursors, sort), (asked, window)
            else:
                readable = scene.expected(table, reader, {}, Window())
                assert set(cursors) <= placed({*readable, *_spread(scene, table)}, sort), (asked, window)
    assert short > 50, short  # the bounds took hold


@pytest.mark.usefixtures("narrow")
def test_a_task_with_its_total_and_another_filter_answers_what_the_whole_table_holds(
    watch: Watch, owner: psycopg.Connection[Any]
) -> None:
    """The first page with a `total` reads the newest rows of the task the reader may read, a member's own actions
    outside of the readable workgroups among them, also where the other filter keeps none of these: the pages together
    hold exactly the rows. Their total is named unless the newest rows of the task are as many as the page looks at and
    hold no more of them than a total says."""
    scene = Scene(watch, owner)
    filters, window = scene.filters(), Window()
    table = owner.execute(READ).fetchall()
    full = 0

    def newest(task: UUID, reader: str | None) -> list[int]:
        """The rows of the task the page looks at, also those no list answers."""
        mine, shown = UUID(watch.mine.id), UUID(watch.mine.default_wg)
        rows = [row for row in table if row[4] == mine and row[6] == task]
        found = [row[0] for row in rows if reader is None or row[2] == UUID(reader) or row[5] == shown]
        return sorted(found, reverse=True)[: query.TARGET_SCAN]

    for task in filters["task"]:
        others = [{name: value} for name in ("wg", "actor", "action", "on_behalf_of") for value in filters[name]]
        for more in ({}, *others):
            asked = {"task": task, **more}
            for user in (watch.admin.id, watch.member.id):
                reader = None if user == watch.admin.id else user
                expected, totals = scene.expected(table, reader, asked, window), list[int | None]()
                found, _cursors = walked(scene, user, asked, window, 7, totals=totals)
                assert found == expected, (asked, reader)
                looked = newest(task, reader)
                unsettled = len(looked) == query.TARGET_SCAN and len({*looked} & {*expected}) <= query.TASK_MAX
                total = None if unsettled else min(len(expected), query.TASK_MAX + 1)
                assert totals == [total], (asked, reader)
                full += unsettled
    assert full > 20, full  # the task has more rows than its first page looks at


@pytest.mark.usefixtures("narrow")
@pytest.mark.parametrize("seconds", [0, 60])
def test_a_task_oldest_first_names_its_total_when_its_first_page_got_to_the_end(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, seconds: int
) -> None:
    """There is no window of the oldest rows: the first page goes up the rows asked for, and its `total` is named when
    it found all of them or more than a total says, never a wrong one."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", seconds)
    scene, named = Scene(watch, owner), 0
    filters, window = scene.filters(), Window()
    table = owner.execute(READ).fetchall()
    for task in filters["task"]:
        for more in ({}, {"action": "task"}, {"action": "session.skills"}):
            asked = {"task": task, **more}
            for user in (watch.admin.id, watch.member.id):
                reader = None if user == watch.admin.id else user
                expected, totals = scene.expected(table, reader, asked, window)[::-1], list[int | None]()
                assert walked(scene, user, asked, window, 7, totals=totals, sort="oldest")[0] == expected, asked
                assert totals[0] in (None, min(len(expected), query.TASK_MAX + 1)), (asked, reader)
                assert totals[0] is not None or not seconds, (asked, reader)
                named += totals[0] is not None
    assert named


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
    steps, scan, days = list[int | str](), walk.scan_statement, walk.days_statement

    def scanned(
        asked: walk.Asked, runs: list[walk.Run], at: int, entries: int, **more: Any
    ) -> tuple[str, dict[str, Any]]:
        steps.append(entries)
        return scan(asked, runs, at, entries, **more)

    def looked(asked: walk.Asked) -> tuple[str, dict[str, Any]]:
        steps.append("days")
        return days(asked)

    monkeypatch.setattr(walk, "scan_statement", scanned)
    monkeypatch.setattr(walk, "days_statement", looked)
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
    whole = [(0, 0, 1000, 400, far[-1], far)]
    assert walk._merged(whole, 201) == (far[walk.PLACES - 1], far[: walk.PLACES])


def _spread(scene: Scene, table: list[tuple[Any, ...]]) -> set[int]:
    """The spread rows of moves in the workgroup the member reads and of the member's own: no list answers them
    (`HIDDEN`), and that one exists tells nothing, since every move writes one."""
    mine, member = UUID(scene.watch.mine.id), UUID(scene.people[1])
    spread = [row for row in table if row[3] == "task.rank" and row[9] == "spread" and row[4] == mine]
    return {row[0] for row in spread if row[5] in scene.readable or row[2] == member}


def _of_the_organization(
    scene: Scene, table: list[tuple[Any, ...]], cursors: list[int], sort: str | None = None
) -> bool:
    """Whether each cursor is a row of the organization or the place directly above one."""
    own = placed((row[0] for row in table if row[4] == UUID(scene.watch.mine.id)), sort)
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
    where = (watch.other.id, watch.other.default_wg, task, session, person, None, "{}")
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
    reads: the member's page holds the readable rows of the task and is at its end."""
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
    assert [row["seq"] for row in page["rows"]] == [BASE + 3, BASE + 2, BASE + 1]
    assert page["next_before"] is None


class Mixed:
    """Rows the admin and the member may both read, with gaps between them, and the rows to put there and above them:
    `foreign`, of another organization or of none, and `hidden`, which the admin reads and the member does not. They
    name the same workgroup, tasks, sessions, targets, actors and person with the same actions at the same times."""

    COUNT, GAP = 130, 10

    def __init__(self, watch: Watch, owner: psycopg.Connection[Any]) -> None:
        self.watch, self.owner, self.random = watch, owner, Random(3857)
        self.org, self.shown, self.secret = watch.mine.id, watch.mine.default_wg, watch.hidden
        self.task, self.session = watch.session(watch.own, self.shown)
        self.closed, self.closed_session = watch.session(watch.own, self.secret)
        self.somebody, self.unknown, self.now = new_id(), new_id(), watch.now().replace(microsecond=0)
        self.target, self.unseen = new_id(), new_id()  # `unseen`: a target of `hidden` and `foreign` rows alone
        rows = []
        for n in range(self.COUNT):
            own = n % 4 == 0  # an action of the member, also where the member reads nothing else
            wg = self.random.choice((self.shown, self.secret, None)) if own else self.shown
            rows.append(self._row(n, 0, self.org, wg, watch.member.id if own else self._actor()))
        self._add(rows)

    def _actor(self) -> str:
        return self.random.choice((self.watch.admin.id, self.somebody, self.session))

    def _row(self, n: int, more: int, org: str | None, wg: str | None, actor: str) -> tuple[Any, ...]:
        works = ((self.task, self.session), (self.closed, self.closed_session), (None, None))
        task, session = self.random.choice(works)
        kind = "main_agent" if actor == self.session else "user"
        action = self.random.choice((*ACTIONS, query.HISTORY, query.HISTORY))
        waited = self.random.randrange(self.COUNT) if n % 17 == 3 else 0
        at = self.now - timedelta(hours=self.COUNT - n + waited)
        person = self.random.choice((self.somebody, self.watch.member.id, None))
        target = self.random.choice((self.target, self.target, self.unseen if more else None))
        return (BASE + self.GAP * n + more, at, actor, kind, action, org, wg, task, session, person, target, "{}")

    def _add(self, rows: list[tuple[Any, ...]]) -> None:
        with self.owner.cursor() as cursor:
            cursor.executemany(SEED, rows)

    def add_foreign(self) -> None:
        places = [(n, more) for n in range(self.COUNT) for more in (1, 2, 3)]
        places += [(self.COUNT + 5, n) for n in range(90)]
        everybody = (self.watch.member.id, self.watch.admin.id, self.somebody, self.session)
        choice = self.random.choice
        self._add(
            [
                self._row(n, more, choice((self.watch.other.id, None)), choice((self.shown, None)), choice(everybody))
                for n, more in places
            ]
        )

    def add_hidden(self) -> None:
        places = [(n, more) for n in range(self.COUNT) for more in (5, 6, 7)]
        places += [(self.COUNT + 15, n) for n in range(90)]
        choice = self.random.choice
        self._add([self._row(n, more, self.org, choice((self.secret, None)), self._actor()) for n, more in places])

    def count(self, *, every: bool) -> None:
        """Counts every row there is, or takes every count away."""
        self.owner.execute("DELETE FROM hub.audit_prefix_count")
        self.owner.execute("UPDATE hub.audit_count_cursor SET seq = 0")
        if every:
            self.owner.execute(FOLD)

    def cases(self) -> list[tuple[dict[str, Any], Window]]:
        """Each filter, some pairs of them and none, with and without an action, in the windows."""
        member, admin = self.watch.member.id, self.watch.admin.id
        single = [
            {},
            *({"actor": UUID(actor)} for actor in (member, admin, self.somebody, self.session)),
            *({"task": UUID(task)} for task in (self.task, self.closed, self.unknown)),
            *({"session": UUID(session)} for session in (self.session, self.closed_session)),
            *({"wg": UUID(wg)} for wg in (self.shown, self.secret)),
            {"on_behalf_of": UUID(self.somebody)},
            {"task": UUID(self.closed), "actor": UUID(member)},
            {"task": UUID(self.task), "wg": UUID(self.secret)},
        ]
        old = self.now - timedelta(hours=self.COUNT // 2)
        windows = [
            Window(),
            Window(old, old + timedelta(hours=7)),
            Window(self.now - timedelta(days=4000), old),
        ]
        actions: tuple[dict[str, Any], ...] = ({}, {"action": "operation"}, {"action": "org.merge_freeze"})
        targets: list[dict[str, Any]] = [
            *({"target": target} for target in (self.target, self.unseen)),
            *({"target": self.target, "wg": UUID(wg)} for wg in (self.shown, self.secret)),
            {"target": self.target, "actor": UUID(member)},
            {"target": self.target, "task": UUID(self.closed)},
        ]
        found = [({**asked, **action}, window) for asked in single for action in actions for window in windows]
        history = (*actions, {"action": query.HISTORY})
        return found + [({**asked, **action}, window) for asked in targets for action in history for window in windows]

    def answers(self, user: str) -> list[Any]:
        """Every page of every case, with the total of a task's first page and of a history's pages."""
        found: list[Any] = []
        for asked, window in self.cases():
            found.append(self._pages(user, asked, window))
        return found

    def _pages(self, user: str, asked: dict[str, Any], window: Window) -> list[tuple[Any, ...]]:
        pages, before = list[tuple[Any, ...]](), None
        with self.watch.hub.pool.connection() as connection:
            while not pages or before is not None:
                with connection.transaction():
                    page = list_audit(
                        connection,
                        UUID(self.org),
                        UUID(user),
                        filters=asked,
                        before=before,
                        limit=20,
                        window=window,
                        paged=True,
                        counted_task=before is None and "task" in asked and "target" not in asked,
                    )
                before = page["next_before"]
                pages.append(([row["seq"] for row in page["rows"]], before, page.get("total")))
        return pages


@pytest.mark.usefixtures("narrow")
@pytest.mark.parametrize("seconds", [0, 60])
def test_rows_a_reader_may_not_read_change_no_page(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, seconds: int
) -> None:
    """Rows, cursors and totals of every page are the same before and after rows are added that the reader may not read:
    between the readable ones, above them, counted and not. An admin reads no row of another organization or of none, a
    member further none of a workgroup the member does not read. `seconds`: every page ends after one step, or goes on
    to its end, so the time decides nothing."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", seconds)
    mixed = Mixed(watch, owner)
    readers = {"admin": watch.admin.id, "member": watch.member.id}
    expected = {}
    for every in (False, True):
        mixed.count(every=every)
        expected.update({(name, every): mixed.answers(user) for name, user in readers.items()})
    cursors = [page[1] for case in expected["member", True] for page in case if page[1] is not None]
    assert len(cursors) > 20  # the lists have pages whose end could tell something
    asked = [filters for filters, _window in mixed.cases()]
    counted = [
        (filters["target"], pages[0][2])
        for filters, pages in zip(asked, expected["member", True], strict=True)
        if filters.get("action") == query.HISTORY and set(filters) <= {"action", "target", "wg"}
    ]
    assert {total for target, total in counted if target == mixed.unseen} == {0}
    totals = {total for target, total in counted if target == mixed.target}
    assert {None} < totals  # more readable rows than a count reads, and a number where they are few
    for add, told in ((mixed.add_foreign, ("admin", "member")), (mixed.add_hidden, ("member",))):
        add()  # the counts stand where they were: the rows above are not counted
        for name in told:
            assert mixed.answers(readers[name]) == expected[name, True], (add, name)
        for every in (False, True):
            mixed.count(every=every)
            for name in told:
                assert mixed.answers(readers[name]) == expected[name, every], (add, name, every)


def test_a_window_is_probed_only_between_the_rows_of_the_organization(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """However long the window: no day for an organization without rows, and at most `DAYS` in one statement."""
    asked, now = {"action": "task.close"}, watch.now().replace(microsecond=0)
    whole = Window(datetime(1, 1, 2, tzinfo=UTC), datetime(9999, 12, 30, tzinfo=UTC))
    probed, jump = list[int](), walk.jump_statement

    def jumped(asked: walk.Asked, first: date, last: date, *more: Any, **known: Any) -> tuple[str, dict[str, Any]]:
        probed.append((last - first).days + 1)
        return jump(asked, first, last, *more, **known)

    monkeypatch.setattr(walk, "jump_statement", jumped)
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)

    def listed(org: UUID) -> list[int]:
        nothing = walk.Asked(org, asked, whole.since, whole.before, ["org_id = %s", "action = %s"], [org, "task.close"])
        probed.clear()
        with watch.hub.pool.connection() as connection:
            page = walk.page(connection, nothing, at=SEQ_MAX, limit=10, columns=COLUMNS, key=KEY)
        assert page.reached is None
        return [record[0] for record in page.records]

    assert (listed(UUID(new_id())), probed) == ([], [])
    org = new_id()
    with owner.cursor() as cursor:
        for n, days in enumerate((400, 350, 0)):
            at = now - timedelta(days=days)
            cursor.execute(SEED, (BASE + n, at, None, "user", "task.close", org, None, None, None, None, None, "{}"))
    assert listed(UUID(org)) == [BASE + 2, BASE + 1, BASE]
    assert probed
    assert max(probed) <= walk.DAYS
    assert sum(probed) == 401


def test_a_group_of_an_action_is_found_by_its_ranges_unless_it_has_too_many(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(walk, "RANGES", 3)
    org, now = UUID(new_id()), watch.now()
    asked = walk.Asked(org, {"action": "read"}, None, None, [], [])

    def sizes(names: list[str]) -> list[int]:
        with owner.cursor() as cursor:
            rows = [
                (BASE + n, now, None, "user", name, org, *([None] * 5), "{}") for n, name in enumerate(names, seen[0])
            ]
            cursor.executemany(SEED, rows)
        seen[0] += len(names)
        with watch.hub.pool.connection() as connection:
            return [len(run) for run in walk._page_runs(connection, asked)]

    seen = [0]
    assert sizes([]) == [0, 1]
    assert sizes(["read.a", "read.b", "read.c"]) == [3, 1]
    assert sizes(["read.d"]) == [1]


def test_one_statement_opens_no_more_ranges_than_its_bound(watch: Watch) -> None:
    """Of the runs of a page the narrowest filters' are kept, and of too many workgroups for one statement a part has
    the ranges of the narrowest alone."""
    member, org = UUID(new_id()), UUID(new_id())
    filters = {"target": "a target", "session": UUID(new_id()), "task": UUID(new_id()), "actor": UUID(new_id())}

    def asks(workgroups: int, filters: dict[str, Any]) -> walk.Asked:
        reader = (member, frozenset(UUID(new_id()) for _ in range(workgroups)))
        return walk.Asked(org, filters, None, None, [], [], reader)

    def kinds(workgroups: int, filters: dict[str, Any]) -> list[tuple[walk.Kind, int]]:
        with watch.hub.pool.connection() as connection:
            runs = walk._page_runs(connection, asks(workgroups, filters))
        assert sum(len(run) for run in runs) <= walk.OPENED
        return [(run[-1][0], len(run)) for run in runs]

    everybody = [(walk.SESSION, 3), (walk.TASK, 3), (walk.TARGET, 3), (walk.WG, 3)]
    assert kinds(3, filters) == everybody
    assert kinds(walk.RANGES, filters) == [(walk.SESSION, walk.RANGES), (walk.TASK, walk.RANGES)]
    assert not asks(walk.RANGES, filters).many
    own = {"target": "a target", "task": UUID(new_id())}
    for asked, kind, mine in (
        (filters, walk.SESSION, []),
        (own, walk.TASK, [walk.OWN_TASK]),
        ({}, walk.WG, [walk.ACTOR]),
    ):
        ask = asks(walk.RANGES + 1, asked)
        assert ask.many
        with watch.hub.pool.connection() as connection:
            part, heads = walk._part_run(connection, ask, (ask.workgroups or [])[:3])
        assert ([of for of, _values in part], heads) == ([kind] * 3, [])
        assert [of for of, _values in walk._own_run(ask)] == mine


def test_the_occurring_actions_come_from_the_rows(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """Also one the hub no longer writes, each with its newest row; an action that only begins alike or lies under
    another key is none, and neither is a row of another organization that names the same workgroup."""
    org, other, wg = UUID(watch.mine.id), UUID(watch.other.id), UUID(watch.hidden)
    rows = [(org, "gone"), (org, "gone.a"), (org, "gone.b"), (org, "gone.b"), (org, "gone_c"), (other, "gone.d")]
    now = watch.now().replace(microsecond=0)
    with owner.cursor() as cursor:
        for n, (where, action) in enumerate(rows):
            place = (where, wg if n in (1, 5) else None, None, None, None, None, "{}")
            cursor.execute(SEED, (BASE + n, now, None, "user", action, *place))

    def occurring(wgs: list[UUID] | None, action: str) -> list[tuple[Any, ...]]:
        with watch.hub.pool.connection() as connection:
            rows: list[tuple[Any, ...]] = connection.execute(*walk.occurring_statement(org, wgs, action)).fetchall()
            return rows

    found = [(None, "gone", BASE, now), (None, "gone.a", BASE + 1, now), (None, "gone.b", BASE + 3, now)]
    assert occurring(None, "gone") == found
    assert occurring(None, "gone.b") == found[2:]
    assert occurring(None, "gon") == []
    assert occurring([UUID(watch.mine.default_wg), wg], "gone") == [(wg, "gone.a", BASE + 1, now)]
    assert occurring([], "gone") == []


def test_the_workgroups_of_a_task_come_from_its_rows(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """Of the organization alone; a task whose rows name more workgroups than a run has ranges is found otherwise."""
    org, task, now = UUID(watch.mine.id), UUID(new_id()), watch.now().replace(microsecond=0)
    wgs = sorted(UUID(new_id()) for _ in range(walk.RANGES + 1))
    places = [(org, wg) for wg in wgs[:-1]] + [(org, None), (UUID(watch.other.id), wgs[-1])]

    def add(first: int, places: list[tuple[UUID, UUID | None]]) -> None:
        with owner.cursor() as cursor:
            rows = [
                (BASE + first + n, now, None, "user", "task.close", where, wg, task, None, None, None, "{}")
                for n, (where, wg) in enumerate(places)
            ]
            cursor.executemany(SEED, rows)

    asked = walk.Asked(org, {"task": task}, None, None, ["org_id = %s", "task_id = %s"], [org, task])
    add(0, places)
    with watch.hub.pool.connection() as connection:
        assert walk.task_run(connection, asked) == tuple((walk.TASK, (task, wg)) for wg in [*wgs[:-1], None])
        add(1000, [(org, wgs[-1])])
        assert walk.task_run(connection, asked) is None
        with connection.transaction():
            page = list_audit(
                connection,
                org,
                UUID(watch.admin.id),
                filters={"task": task},
                before=None,
                limit=5,
                window=Window(),
                counted_task=True,
            )
    seqs = [BASE + 1000, *(BASE + n for n in range(walk.RANGES, walk.RANGES - 4, -1))]
    assert ([row["seq"] for row in page["rows"]], page["total"]) == (seqs, walk.RANGES + 2)


VOLUME = """
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id, on_behalf_of,
  target_id, detail, prev_hash, hash)
SELECT 1000000 + n, %(now)s - (60000 - n) * interval '1 minute', CASE WHEN n %% 3 = 0 THEN %(user)s ELSE %(else)s END,
  'user', CASE WHEN n %% 20000 = 5 THEN 'session.skills' ELSE 'operation.accepted' END, 'ok',
  CASE WHEN n > 50000 THEN %(other)s ELSE %(org)s END, CASE WHEN n %% 2 = 0 THEN %(wg)s END,
  CASE WHEN n %% 4 = 0 THEN %(task)s END, CASE WHEN n %% 4 = 0 THEN %(session)s END,
  CASE WHEN n %% 5 = 0 THEN %(user)s END, CASE WHEN n %% 4 < 2 THEN 'a target' END, '{}'::jsonb, repeat('a', 64),
  repeat('b', 64)
FROM generate_series(1, 60000) n
"""
"""60,000 rows of 42 days, the newest 10,000 of another organization; half of all name one target."""


def scans(found: dict[str, Any]) -> list[tuple[str, int]]:
    """Per scan of `hub.audit` below a plan its index and the entries or rows it read, the filtered ones included."""
    own = []
    if found.get("Relation Name") == "audit":
        removed = found.get("Rows Removed by Filter", 0)
        index = found.get("Index Name", found["Node Type"])
        own = [(index, round((found["Actual Rows"] + removed) * found["Actual Loops"]))]
    return own + [scan for part in found.get("Plans", ()) for scan in scans(part)]


def explain(watch: Watch, prepare: str, statement: tuple[str, Any], mode: str) -> list[tuple[str, int]]:
    """The scans of a statement run behind `prepare`, with a plan for its values or one for all (`mode`)."""
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute(prepare)
        connection.execute(sql.SQL("SET LOCAL plan_cache_mode = {}").format(sql.Identifier(mode)))
        line = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement[0]}", statement[1], prepare=True)
        plan = line.fetchall()[0][0]
    return scans(plan[0]["Plan"])


def every_run(watch: Watch, ask: walk.Asked) -> list[walk.Run]:
    """The runs of a page, its action filter with three actions there could be."""
    wgs = list[UUID | None](ask.workgroups or ()) or [None]
    kinds = [(wg, action) for wg in wgs for action in ("session", "session.idle", "session.skills")]
    with watch.hub.pool.connection() as connection:
        narrow = [walk.narrow_run(connection, ask, name) for name in walk._NARROW if name in ask.filters]
    return [*(run for run in narrow if run is not None), *walk.runs_of(ask, kinds)]


def counted_within_its_bound(watch: Watch, history: walk.Asked, mode: str) -> None:
    """The total of a member's history merges the ranges of the two indexes of a target: it reads each entry once, and
    of each range at most one more than it needs."""
    run = every_run(watch, history)[0]
    assert {kind for kind, _values in run} == {walk.TARGET, walk.OWN_TARGET}
    count = walk.count_statement(history, run, query.HISTORY_SCAN, query.HISTORY_MAX)
    counted = explain(watch, walk.PINNED, count, mode)
    assert {used for used, _read in counted} == {"audit_org_target_ranges", "audit_own_target"}, (mode, counted)
    # an own action in the workgroup is an entry of both ranges, passed once
    assert query.HISTORY_SCAN < sum(read for _index, read in counted) <= 2 * query.HISTORY_SCAN + 3, (mode, counted)


@pytest.mark.parametrize("oldest", [False, True], ids=["newest first", "oldest first"])
def test_every_statement_reads_its_index_and_no_more_than_its_bound(
    watch: Watch, owner: psycopg.Connection[Any], oldest: bool
) -> None:
    """Before the table has statistics and after, with a plan for the values and with one for all values; also for an
    organization without rows. Without statistics the cost of two indexes decides which one serves an action of a
    workgroup (`walk.scan_statement`), and it differs with the IDs: either may, within the same bound."""
    org, now = UUID(watch.mine.id), watch.now()
    ids = {name: UUID(new_id()) for name in ("user", "else", "other", "wg", "task", "session")}
    owner.execute("ALTER TABLE hub.audit SET (autovacuum_enabled = false)")
    owner.execute(VOLUME, {**ids, "org": org, "now": now})
    owner.execute(FOLD)
    old = now - timedelta(days=30)
    everything = {"task": ids["task"], "session": ids["session"], "actor": ids["user"], "on_behalf_of": ids["user"]}
    member = (ids["user"], frozenset({ids["wg"], UUID(new_id())}))

    def asks(
        filters: dict[str, Any],
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        reader: tuple[UUID, frozenset[UUID]] | None = None,
        where: UUID = org,
    ) -> walk.Asked:
        return walk.Asked(where, filters, since, until, ["org_id = %s", HIDDEN], [where], reader, oldest)

    narrow = {"task": ids["task"], "session": ids["session"], "target": "a target"}
    asked = {
        "admin": asks(
            {**everything, "target": "a target", "action": "session"}, since=old, until=old + timedelta(hours=9)
        ),
        "workgroup": asks({"wg": ids["wg"], "action": "session"}),
        "member": asks({**narrow, "action": "session"}, reader=member),
        "empty": asks({**everything, "action": "session"}, where=UUID(new_id())),
    }
    indexes = {
        "admin": {
            "audit_org",
            "audit_org_action",
            "audit_org_task_ranges",
            "audit_org_session_ranges",
            "audit_org_target_ranges",
            "audit_actor",
            "audit_on_behalf_of",
        },
        "workgroup": {"audit_wg", "audit_wg_action"},
        "member": {
            "audit_wg",
            "audit_wg_action",
            "audit_actor",
            "audit_org_task_ranges",
            "audit_org_session_ranges",
            "audit_own_task",
            "audit_own_session",
            "audit_org_target_ranges",
            "audit_own_target",
        },
    }
    indexes["empty"] = indexes["admin"] - {"audit_org_target_ranges"}  # its list names no target
    history = asks({"target": "a target", "action": "session"}, reader=member)  # few fit: the count reads its bound

    for analyzed in (False, True):
        if analyzed:
            owner.execute("ANALYZE hub.audit")
        for mode in ("force_custom_plan", "force_generic_plan"):
            context = (analyzed, mode)
            for name, ask in asked.items():
                named, runs = set[str](), every_run(watch, ask)
                occurring = walk.occurring_statement(ask.org, ask.workgroups, "session")
                found = explain(watch, walk.PINNED, occurring, mode)
                index = "audit_org_action" if ask.workgroups is None else "audit_wg_action"
                assert {used for used, _read in found} == {index}, (context, name, found)
                assert sum(read for _index, read in found) <= 3, (context, name, found)
                for at in (SEQ_MAX, ask.place(BASE + 20_000)):
                    found = explain(watch, walk.PINNED, walk.scan_statement(ask, runs, at, walk.ENTRIES), mode)
                    named |= {used for used, _read in found}
                    assert sum(read for _index, read in found) <= walk.ENTRIES * len(runs), (context, name, found)
                    assert sum(read for used, read in found if "target" in used) <= walk.ENTRIES / 2, (context, found)
                either = set[str]() if analyzed or ask.workgroups is None else {"audit_org_action", "audit_wg_action"}
                assert named - either == indexes[name] - either, (context, name)
                days = explain(watch, walk.PINNED, walk.days_statement(ask), mode)
                assert {used for used, _read in days} == {"audit_org_day"}, (context, name, days)
                assert sum(read for _index, read in days) <= 2, (context, name, days)
            for kind, value in ((walk.TASK, ids["task"]), (walk.SESSION, ids["session"]), (walk.TASK, UUID(new_id()))):
                places = explain(watch, walk.PINNED, walk.places_statement(org, kind, value), mode)
                assert {used for used, _read in places} == {kind.index}, (context, places)
                assert sum(read for _index, read in places) <= 2, (context, places)
            counted_within_its_bound(watch, history, mode)
            first, last = old.date(), (old + timedelta(days=walk.DAYS - 1)).date()
            jump = walk.jump_statement(asked["admin"], first, last, SEQ_MAX, {first: SEQ_MAX})
            jumped = explain(watch, walk.PINNED, jump, mode)
            assert {used for used, _read in jumped} == {"audit_org_day"}, (context, jumped)
            assert sum(read for _index, read in jumped) <= walk.EDGE + walk.DAYS, (context, jumped)
            top = walk.top_statement(asked["member"], sorted(member[1]), [SEQ_MAX] * 2, walk.PARTS)
            looked = explain(watch, walk.PINNED, top, mode)
            assert {used for used, _read in looked} == {"audit_wg"}, (context, looked)
            assert sum(read for _index, read in looked) <= 2, (context, looked)
            rows = walk.rows_statement(asked["admin"], COLUMNS, list(range(BASE + 1, BASE + 1 + walk.ROWS)))
            read_rows = explain(watch, ahead.ON, rows, mode)
            assert [read for _index, read in read_rows] == [walk.ROWS], (context, read_rows)
    assert walk.ROWS == TARGET_SCAN


def test_a_window_names_its_first_and_last_day() -> None:
    """The days a window cuts, in UTC; an end at midnight does not touch the day it names."""

    def cut(since: datetime | None, until: datetime | None) -> list[date]:
        return [day for day in walk._cut(walk.Asked(UUID(int=1), {}, since, until, [], [])) if day is not None]

    def day(number: int) -> datetime:
        return datetime(2026, 12, number, tzinfo=UTC)

    assert cut(day(1), day(3)) == [date(2026, 12, 1), date(2026, 12, 2)]
    assert cut(day(1), None) == [date(2026, 12, 1)]
    assert cut(None, day(3) + timedelta(microseconds=1)) == [date(2026, 12, 3)]


class Crowd(Scene):
    """A member of `READABLE` workgroups, whose rows lie among those of as many the member does not read: the tasks,
    sessions and targets have rows in any of them."""

    READABLE = 23

    def __init__(self, watch: Watch, owner: psycopg.Connection[Any]) -> None:
        self.watch, self.random = watch, Random(4070)
        wgs = [UUID(new_id()) for _ in range(2 * self.READABLE)]
        shown = wgs[: self.READABLE]
        admit(watch, owner, wgs, shown)
        self.readable = {UUID(watch.mine.default_wg), *shown}
        self.tasks = [(new_id(), new_id()) for _ in range(3)]
        self.now = watch.now().replace(microsecond=0)
        self.people = [watch.admin.id, watch.member.id, new_id()]
        self.targets = [new_id(), "a target of few rows"]
        choice, rows = self.random.choice, []
        for n in range(ROWS):
            waited = self.random.randrange(ROWS) if n % 13 == 0 else 0
            action = choice((*ACTIONS, query.HISTORY)) if n % 97 else "session.skills"
            task, session = choice(self.tasks) if n % 3 else (None, None)
            target = self.targets[1] if n % 41 == 0 else choice((self.targets[0], None))
            at, cause = self.now - timedelta(hours=ROWS - n + waited), choice(("spread", "drag"))
            detail = json.dumps({"cause": cause} if action == "task.rank" else {})
            person = choice((*self.people, self.people[2], self.people[2]))
            place = (choice((*wgs, *shown, None)), task, session, choice((*self.people, None)), target, detail)
            rows.append((BASE + n, at, person, "user", action, watch.mine.id, *place))
        with owner.cursor() as cursor:
            cursor.executemany(SEED, rows)

    def filters(self) -> dict[str, list[Any]]:
        wgs = [next(iter(self.readable)), UUID(self.watch.hidden)]
        return {**super().filters(), "wg": wgs}


def admit(watch: Watch, owner: psycopg.Connection[Any], wgs: list[UUID], shown: list[UUID]) -> None:
    """Adds the workgroups `wgs` to the organization; the member reads `shown`."""
    values = {"org": watch.mine.id, "member": watch.member.id, "wgs": wgs, "shown": shown}
    owner.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq)"
        " SELECT id, %(org)s, false, 0 FROM unnest(%(wgs)s::uuid[]) AS k (id)",
        values,
    )
    owner.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)"
        " SELECT id, %(member)s, 'read', 0 FROM unnest(%(shown)s::uuid[]) AS k (id)",
        values,
    )


@pytest.fixture
def crowded(narrow: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The small bounds, and fewer ranges a statement than the member of `Crowd` has workgroups."""
    for name, value in {"RANGES": 4, "OPENED": 7, "PARTS": 400}.items():
        monkeypatch.setattr(walk, name, value)


def uneven(monkeypatch: pytest.MonkeyPatch, random: Random) -> None:
    """A clock of its own for the pages: some end in the search of the workgroups, some in a step behind it."""
    now = [0.0]

    def clock() -> float:
        now[0] += random.random() * 0.002
        return now[0]

    monkeypatch.setattr(walk, "clock", clock)


@pytest.mark.usefixtures("crowded")
@pytest.mark.parametrize(("hurried", "folded"), [(True, False), (True, True), (False, True)])
@pytest.mark.parametrize("sort", [None, "oldest"])
def test_a_member_of_many_workgroups_gets_what_the_whole_table_holds(
    watch: Watch,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    *,
    hurried: bool,
    folded: bool,
    sort: str | None,
) -> None:
    """The pages of each filter, in every window and in random combinations, together hold exactly the readable rows,
    each once and in order, with cursors that name such rows or the place directly above one alone; also when a page's
    time ends in the search of the workgroups, whose first page names the place it was asked for. The same oldest
    first."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 0.03 if hurried else 60)
    scene, searches = Crowd(watch, owner), list[int]()
    if hurried:
        uneven(monkeypatch, scene.random)
    if folded:
        owner.execute(FOLD)
    filters, windows, table = scene.filters(), scene.windows(), owner.execute(READ).fetchall()
    if sort is not None:
        del filters["target"]
    cases: list[tuple[dict[str, Any], Window]] = [({}, window) for window in windows]
    cases += [({name: value}, windows[0]) for name, values in filters.items() for value in values]
    for _ in range(50):
        names = scene.random.sample(sorted(filters), scene.random.choice((1, 2, 2, 3)))
        cases.append(({name: scene.random.choice(filters[name]) for name in names}, scene.random.choice(windows)))
    member = watch.member.id
    named = placed({*scene.expected(table, member, {}, Window()), *_spread(scene, table)}, sort)
    assert len(named) > ROWS / 2
    for asked, window in cases:
        limit = scene.random.choice((3, 7, 30))
        found, cursors = walked(scene, member, asked, window, limit, searches=searches, sort=sort)
        assert found == ordered(scene.expected(table, member, asked, window), sort), (asked, window)
        assert all(cursor in named or cursor - 1 in named or cursor == SEQ_MAX for cursor in cursors), (asked, window)
    assert all(place in named or place + 1 in named or place == 0 for place in searches)
    assert (len(searches) > 50) == hurried, len(searches)


SPREAD = """
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, detail, prev_hash, hash)
SELECT 1000000 + n, %(now)s - (%(count)s - n) * interval '75 days' / %(count)s, %(actor)s, 'user',
  (%(actions)s::text[])[1 + (hashint4(n) & 1073741823) %% cardinality(%(actions)s::text[])], 'ok', %(org)s,
  (%(wgs)s::uuid[])[1 + (hashint4(n * 7) & 1073741823) %% cardinality(%(wgs)s::uuid[])], '{}'::jsonb, repeat('a', 64),
  repeat('b', 64)
FROM generate_series(1, %(count)s) n
"""


def spread(watch: Watch, owner: psycopg.Connection[Any], workgroups: int, count: int) -> list[UUID]:
    """`count` rows of 75 days, spread over `workgroups` the member reads and as if at random over the `ACTIONS`."""
    wgs = [UUID(new_id()) for _ in range(workgroups)]
    admit(watch, owner, wgs, wgs)
    values = {"now": watch.now(), "count": count, "actor": watch.admin.id, "org": watch.mine.id, "wgs": wgs}
    owner.execute(SPREAD, {**values, "actions": list(ACTIONS)})
    owner.execute(FOLD)
    owner.execute("ANALYZE hub.audit")
    return wgs


@pytest.mark.parametrize(
    "case", [(2500, 100_000, {}, 30), (1700, 60_000, {"action": "task"}, 0)], ids=["an old window", "a group"]
)
def test_a_search_through_several_pages_gets_the_list_as_far_as_it_read(
    watch: Watch,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[int, int, dict[str, Any], int],
) -> None:
    """Every page ends after one part of the search or one step behind it: 50 rows of a list that is full of them take
    at most two searches, also where the newest entries of every workgroup are newer than the window. Before, a search
    answered the row at its newest place alone, if it matched: 0 and 8 rows after 400 pages."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 0)
    workgroups, count, asked, days = case
    spread(watch, owner, workgroups, count)
    window, found, before, pages = Window(before=watch.now() - timedelta(days=days)), list[int](), None, 0
    with watch.hub.pool.connection() as connection:
        while len(found) < 50:
            with connection.transaction():
                page = list_audit(
                    connection,
                    UUID(watch.mine.id),
                    UUID(watch.member.id),
                    filters=asked,
                    before=before,
                    limit=50,
                    window=window if days else Window(),
                )
            found += [row["seq"] for row in page["rows"]]
            before, pages = page["next_before"], pages + 1
            assert before is not None
            assert len(before) <= paging.CURSOR_MAX
            assert pages <= 2 * (2 * workgroups // walk.RANGES + 4), (pages, len(found))
    names = [name for name in ACTIONS if not asked or name.startswith("task.")]
    plain = owner.execute(
        f"SELECT seq FROM hub.audit WHERE org_id = %s AND wg_id IS NOT NULL AND action = ANY(%s) AND {HIDDEN}"
        " AND seq > 1000000 AND at < %s ORDER BY seq DESC LIMIT %s",
        (watch.mine.id, names, window.before if days else datetime.max.replace(tzinfo=UTC), len(found)),
    ).fetchall()
    assert found == [row[0] for row in plain]


@pytest.mark.parametrize(("asked", "days"), [({}, 0), ({}, 30), ({"action": "task"}, 0)])
def test_each_page_of_1700_workgroups_is_what_the_table_holds_while_rights_change(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, asked: dict[str, Any], days: int
) -> None:
    """The rows of every page are all the member may read, at the time of that page, between its cursor and the one
    before, and no others: also after a right was withdrawn or given between two pages, in a search or behind it."""
    random, searching = Random(4162), {True: 0, False: 0}
    wgs = spread(watch, owner, 1700, 4000)
    uneven(monkeypatch, random)
    until = watch.now() - timedelta(days=days)
    table = [
        (seq, wg)
        for seq, at, _actor, action, org, wg, *_more, cause, _target in owner.execute(READ).fetchall()
        if org == UUID(watch.mine.id) and seq > BASE and (not days or at < until)
        if (not asked or action.startswith("task.")) and (action, cause) != ("task.rank", "spread")
    ]
    withdrawn, place, before = set[UUID](), SEQ_MAX + 1, None
    with watch.hub.pool.connection() as connection:
        while True:
            # 0: also a page that ends with a search
            monkeypatch.setattr(walk, "PAGE_SECONDS", random.choice((0, 0.03)))
            with connection.transaction():
                page = list_audit(
                    connection,
                    UUID(watch.mine.id),
                    UUID(watch.member.id),
                    filters=asked,
                    before=before,
                    limit=50,
                    window=Window(before=until) if days else Window(),
                )
            following = page["next_before"]
            reached, searched = (BASE, None) if following is None else decode_place(following)
            rows = [row["seq"] for row in page["rows"] if row["seq"] > BASE]
            assert rows == [seq for seq, wg in table if reached <= seq < place and wg not in withdrawn]
            if following is None:
                break
            assert following != before
            place, before = reached, following
            within = searched is not None and searched.searched < len(wgs)
            if random.random() < (0.1 if within else 0.7):
                searching[within] += 1
                wg = random.choice([*withdrawn, *random.sample(wgs, 2)])
                withdrawn ^= {wg}
                owner.execute(
                    "UPDATE hub.wg_access SET revoked_seq = %s WHERE wg_id = %s AND user_id = %s",
                    (99 if wg in withdrawn else None, wg, watch.member.id),
                )
    assert min(searching.values()) > 0, searching


@pytest.mark.usefixtures("crowded")
@pytest.mark.parametrize("seconds", [0, 60])
@pytest.mark.parametrize("sort", [None, "oldest"])
def test_rows_a_member_of_many_workgroups_may_not_read_change_no_page(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, seconds: int, sort: str | None
) -> None:
    """Rows of other workgroups, of none and of another organization, on the side the list begins on, with the same
    tasks, targets, actions and times: every page and cursor stays the same, also those of a search through several
    pages (`seconds` 0)."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", seconds)
    scene = Crowd(watch, owner)
    owner.execute(FOLD)
    windows = scene.windows()
    asks: list[dict[str, Any]] = [
        {},
        {"action": "read"},
        {"task": UUID(scene.tasks[0][0])},
        {"target": scene.targets[0]},
    ]
    if sort is not None:
        asks.pop()  # it does not combine with `target`
    cases = [(asked, window) for asked in asks for window in (windows[0], windows[2], windows[4])]

    def pages() -> list[Any]:
        return [walked(scene, watch.member.id, asked, window, 7, sort=sort) for asked, window in cases]

    before = pages()
    place = (scene.tasks[0][0], None, None, scene.targets[0], "{}")
    first = BASE + 2000 if sort is None else BASE - 2000
    rows = [
        (first + n, scene.now - timedelta(hours=n), scene.people[2], "user", ACTIONS[n % 6], org, wg, *place)
        for n, (org, wg) in enumerate(
            [(watch.mine.id, watch.hidden), (watch.mine.id, None), (watch.other.id, None)] * (ROWS // 3)
        )
    ]
    with owner.cursor() as cursor:
        cursor.executemany(SEED, rows)
    owner.execute(FOLD)
    assert pages() == before


def older(cursor: str, readable: list[UUID]) -> str:
    """The cursor of an unfinished search in the form of #4162."""
    seq, searched = decode_place(cursor)
    assert searched is not None
    return b64u_encode(canonical({"newest": 1, "seq": seq, "wg": str(readable[searched.searched - 1])}))


WRITTEN = """
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, detail, prev_hash, hash)
VALUES (%s, %s, %s, 'user', 'task.close', 'ok', %s, %s, '{}'::jsonb, repeat('a', 64), repeat('b', 64))
"""


@pytest.mark.parametrize("old", [False, True], ids=["the cursor", "a cursor of #4162"])
@pytest.mark.parametrize("asked", [{}, {"action": "task"}, {"before": 30}], ids=["every row", "a group", "a window"])
@pytest.mark.parametrize("seconds", [0, 0.03])
def test_rows_written_between_the_pages_of_a_search_leave_no_gap(
    watch: Watch,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    *,
    asked: dict[str, Any],
    old: bool,
    seconds: float,
) -> None:
    """After every page rows are written, the older of them in a workgroup searched and not kept, then in a kept one,
    one not searched yet and an own action, some with an old `at` as a row that waited has. The list shows every row
    that existed when its search began, and between two rows it shows it leaves out none."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", seconds)
    if seconds:
        uneven(monkeypatch, Random(4207))
    wgs, filters = spread(watch, owner, 1700, 6000), dict(asked)
    until = watch.now() - timedelta(days=filters.pop("before", 0))
    window = Window(before=until) if asked.get("before") else Window()
    readable = sorted([*wgs, UUID(watch.mine.default_wg)])
    member, last, late = watch.member.id, BASE + 6000, until - timedelta(days=1)
    found, before, begun, pages, written = list[int](), None, last, 0, {"left": 0, "kept": 0, "ahead": 0}

    def write(wg: UUID | None, actor: str = watch.admin.id) -> None:
        nonlocal last
        last += 1
        at = late if window.before or last % 2 else watch.now()
        owner.execute(WRITTEN, (last, at, actor, watch.mine.id, wg))

    while len(found) < 120:
        with watch.hub.pool.connection() as connection, connection.transaction():
            org = UUID(watch.mine.id)
            page = list_audit(connection, org, UUID(member), filters=filters, before=before, limit=50, window=window)
        found += [row["seq"] for row in page["rows"]]
        before, pages = page["next_before"], pages + 1
        assert before is not None
        assert len(before) <= paging.CURSOR_MAX
        assert pages < 300
        searched = decode_place(before)[1]
        if searched is None or searched.searched == 0:
            write(readable[0])
            continue
        kept = {number for number, _place in searched.best}
        left = [number for number in range(searched.searched) if number not in kept]
        ahead = range(searched.searched, len(readable))
        for name, numbers in (("left", left), ("kept", sorted(kept)), ("ahead", ahead)):
            if numbers:
                write(readable[numbers[pages % len(numbers)]])
                written[name] += 1
        write(None, member)
        if old and pages == 1:
            before, begun = older(before, readable), last
    table = owner.execute(READ).fetchall()
    expected = [
        row[0]
        for row in table
        if row[4] == org and (row[5] in readable or row[2] == UUID(member))
        if (row[3], row[9]) != ("task.rank", "spread")
        if (not filters or row[3].startswith("task.")) and (window.before is None or row[1] < window.before)
    ]
    assert found == expected[expected.index(found[0]) :][: len(found)]  # no gap and nothing twice
    assert found[0] == next(seq for seq in expected if seq <= begun)
    assert min(written.values()) > 2, written


def forged(random: Random, readable: set[UUID], places: list[int], bounds: list[bytes]) -> list[str]:
    """Cursors nobody was given, in both forms the list accepts, with `places` in every field that holds one, for all
    workgroups searched or a part of them, with the digest of the reader's own list or another one, and where a cursor
    has a bound with each of `bounds`."""
    wgs, found = sorted(readable), list[str]()
    for seq in places:
        for place in places:
            if place >= seq:
                continue
            found.append(b64u_encode(canonical({"newest": place, "seq": seq, "wg": str(wgs[-1])})))
            if place + 700 > LARGEST:
                continue
            for searched in (len(wgs) // 2, len(wgs)):
                kept = random.sample(range(searched), 2)
                best = tuple(zip(kept, (place + 700, place + 1), strict=True))
                forms = [(digest(wgs), ()), (digest(wgs), best), (bytes(6), best)]
                sealed = bounds if seq == SEQ_MAX else [b""]
                found += [
                    b64u_encode(Search(of, searched, place, held, blob).packed(seq))
                    for of, held in forms
                    for blob in sealed
                ]
    return found


@pytest.mark.usefixtures("crowded")
@pytest.mark.parametrize("seconds", [0, 60])
@pytest.mark.parametrize("ranges", [4, 100], ids=["many workgroups", "few workgroups"])
def test_a_forged_cursor_tells_nothing_of_rows_its_reader_may_not_read(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, seconds: int, ranges: int
) -> None:
    """Every answer to a cursor with any value in any field is the same, byte for byte, before and after rows of others
    are written: the newest `seq` of the audit shows in none, also when a cursor names it or a place next to it, has the
    bound of an own search, that of another member or one made up. The bound of a new search alone differs, as it does
    without any row written, and is equally long. The same holds for a reader whom changed rights left with few enough
    workgroups for one statement."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", seconds)
    monkeypatch.setattr(walk, "RANGES", ranges)
    scene, random = Crowd(watch, owner), Random(4207)
    owner.execute(FOLD)
    head, further = BASE + ROWS - 1, 3
    near = [head - 1, head, head + 1, head + further, head + further + 1]
    others_bound = bound.sealed(KEY, UUID(watch.mine.id), UUID(watch.admin.id), head)
    bounds = [bound.sealed(KEY, UUID(watch.mine.id), UUID(watch.member.id), seq) for seq in (head, head + 1, 0)]
    bounds += [others_bound, bytes(bound.SEALED), random.randbytes(bound.SEALED)]
    cursors = forged(random, scene.readable, [1, BASE + ROWS // 2, *near, SEQ_MAX], bounds)
    asks: list[tuple[dict[str, Any], Window]] = [({}, Window()), ({"action": "nope"}, Window())]
    asks.append(({"action": "task"}, scene.windows()[2]))

    def answers() -> list[str]:
        found, org = list[str](), UUID(watch.mine.id)
        with watch.hub.pool.connection() as connection:
            for asked, window in asks:
                for before in cursors:
                    with connection.transaction():
                        page = list_audit(
                            connection,
                            org,
                            UUID(watch.member.id),
                            filters=asked,
                            before=before,
                            limit=5,
                            window=window,
                        )
                    following = page["next_before"]
                    if following is not None and (searched := decode_place(following)[1]) is not None:
                        reached = decode_place(following)[0]
                        assert len(searched.bound) == (bound.SEALED if reached == SEQ_MAX else 0)
                        page["next_before"] = (len(following), reached, replace(searched, bound=b""))
                    found.append(json.dumps(page, default=str))
        return found

    before = answers()
    place = (scene.tasks[0][0], None, None, scene.targets[0], "{}")
    others = [(watch.mine.id, watch.hidden), (watch.mine.id, None), (watch.other.id, None)]
    with owner.cursor() as cursor:
        for n, (org, wg) in enumerate(others, start=1):
            cursor.execute(SEED, (head + n, scene.now, scene.people[2], "user", "task.close", org, wg, *place))
    assert len(others) == further
    assert answers() == before
    assert len(cursors) > 200


@pytest.mark.parametrize("old", [False, True], ids=["the cursor", "a cursor of #4162"])
@pytest.mark.parametrize("given", [True, False], ids=["given", "withdrawn"])
def test_a_right_changed_within_an_empty_search_leaves_no_row_out(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, given: bool, old: bool
) -> None:
    """101 workgroups, of which a page searches a part and finds no row. Then a right is given for one that sorts before
    all of them and holds the only row, or one is withdrawn so that the only row's workgroup takes the number of one
    searched: the pages after it find the row."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 0)
    wgs = sorted([UUID(new_id()) for _ in range(101)])
    admit(watch, owner, wgs, wgs[1:] if given else wgs)
    change = "UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %s AND user_id = %s"
    if given:
        change = "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'read', 99)"
    found, before, member = list[int](), None, UUID(watch.member.id)

    def page() -> dict[str, Any]:
        with watch.hub.pool.connection() as connection, connection.transaction():
            asked, org = {"action": "task.close"}, UUID(watch.mine.id)
            return list_audit(connection, org, member, filters=asked, before=before, limit=5, window=Window())

    readable = sorted([*wgs[given:], UUID(watch.mine.default_wg)])
    searched = decode_place(page()["next_before"])[1]
    assert searched is not None
    assert 0 < searched.searched < 101
    holder = wgs[0] if given else readable[searched.searched]
    row = (BASE, watch.now(), watch.admin.id, "user", "task.close", watch.mine.id, holder)
    with owner.cursor() as cursor:
        cursor.execute(SEED, (*row, None, None, None, None, "{}"))
    first = page()
    before = first["next_before"]
    assert first["rows"] == []
    again = decode_place(before)[1]
    assert again is not None
    assert replace(again, bound=b"") == replace(searched, bound=b"")
    assert again.bound != searched.bound  # tells nothing of what was written between the two
    if old:
        before = older(before, readable)
    owner.execute(change, (wgs[0], member))
    while before is not None:
        following = page()
        found += [row["seq"] for row in following["rows"]]
        assert following["next_before"] != before
        before = following["next_before"]
    assert found == [BASE]


CHANGES = {
    "102 to 101": (102, "withdrawn"),
    "101 to 100": (101, "withdrawn"),
    "101 to 102": (101, "given"),
    "101 to another 101": (101, "given and withdrawn"),
    "101 to an admin": (101, "admin"),
    "100 to 101": (100, "given"),
}
"""How many workgroups the member reads when a list begins, and which right changes behind its first page."""
RIGHTS = {
    "given": "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)"
    " VALUES (%(given)s, %(member)s, 'read', 99)",
    "withdrawn": "UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %(withdrawn)s AND user_id = %(member)s",
    "admin": "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %(org)s AND principal_id = %(member)s",
}
"""The statement of each change of `CHANGES`."""


@pytest.mark.parametrize("written", ["searched", "not searched", "given", "own"])
@pytest.mark.parametrize("asked", [{}, {"target": "a target"}], ids=["every row", "a target"])
@pytest.mark.parametrize(("workgroups", "change"), CHANGES.values(), ids=CHANGES)
def test_a_right_changed_within_a_search_shows_no_row_written_after_its_start(
    watch: Watch,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    *,
    workgroups: int,
    change: str,
    asked: dict[str, Any],
    written: str,
) -> None:
    """Behind the first page of a list the rights of its reader change, and from then on rows are written before every
    page, in a workgroup searched already, one not searched yet, the one given or as an own action. The pages hold the
    rows there were when the list began that the reader may read, each once; a list loaded again begins with the last
    row written. Their cursors name nothing of the newest row of the audit at the start, which the member may not read.

    The list of 100 workgroups needs no bound, since its first page ends below its newest row: it holds on the old
    state as well."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 0)
    wgs = sorted(UUID(new_id()) for _ in range(workgroups))  # all but the first one and the default one are readable
    given, withdrawn, last = wgs[0], wgs[1], BASE + workgroups + 9
    admit(watch, owner, wgs, wgs[1:])
    org, member, admin = UUID(watch.mine.id), UUID(watch.member.id), change == "admin"

    def write(seq: int, wg: UUID | str | None, actor: str) -> None:
        with owner.cursor() as cursor:
            row = (seq, watch.now(), actor, "user", "task.close", org, wg, None, None, None, "a target", "{}")
            cursor.execute(SEED, row)

    def listed(before: str | None) -> dict[str, Any]:
        with watch.hub.pool.connection() as connection, connection.transaction():
            return list_audit(connection, org, member, filters=asked, before=before, limit=20, window=Window())

    for number, wg in enumerate(wgs):  # the row of the one given is the oldest
        write(BASE + number, wg, watch.admin.id)
    write(last, watch.hidden, watch.admin.id)
    begun, first = last, listed(None)
    found, before, readable = [row["seq"] for row in first["rows"]], first["next_before"], {*wgs[1:]}
    if workgroups > walk.RANGES:
        assert found == []
        searched = decode_place(before)[1]
        assert searched is not None
        assert 3 < searched.searched < workgroups
    for name, statement in RIGHTS.items():
        if name in change:
            owner.execute(statement, {"org": org, "member": member, "given": given, "withdrawn": withdrawn})
    readable |= {given} if "given" in change else set()
    readable -= {withdrawn} if "withdrawn" in change else set()
    place = {"searched": wgs[2], "not searched": wgs[-1], "given": given, "own": None}[written]
    pages = 1
    while before is not None:
        last, pages = last + 1, pages + 1
        write(last, place, watch.member.id if written == "own" else watch.admin.id)
        page = listed(before)
        found += [row["seq"] for row in page["rows"]]
        assert page["next_before"] != before
        before = page["next_before"]
        if before is not None and not admin:
            reached = decode_place(before)[0]
            assert reached == SEQ_MAX or reached <= BASE + workgroups
        assert pages < 100
    readable.add(UUID(watch.mine.default_wg))
    table = [row for row in owner.execute(READ).fetchall() if row[4] == org]
    assert not any(row[3] == "task.rank" for row in table)  # none the list hides
    mine = [
        row[0]
        for row in table
        if (admin or row[5] in readable or row[2] == member) and (not asked or row[10] == asked["target"])
    ]
    assert found == [seq for seq in mine if seq <= begun]
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    assert listed(None)["rows"][0]["seq"] == mine[0]
    assert mine[0] == last or (written == "given" and "given" not in change)


def test_a_task_in_one_of_many_workgroups_gets_its_total_from_one_step(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A member of 101 workgroups asks for the rows of a task in one of them, or for the own ones, whose only one is
    older than `TARGET_SCAN` others. Once the time of the page has passed before the newest rows of the task are found,
    the request goes down the rows asked for: they lie in one range, so it reaches their end and names their number,
    which those newest rows would not settle. Without a filter it does not get through the workgroups and names none."""
    wgs = [UUID(new_id()) for _ in range(walk.RANGES)]
    admit(watch, owner, wgs, wgs)
    task, member = new_id(), UUID(watch.member.id)
    with owner.cursor() as cursor:
        for n in range(TARGET_SCAN + 1):
            who, wg = (watch.admin.id, wgs[1]) if n else (watch.member.id, wgs[0])
            row = (BASE + n, watch.now(), who, "user", "task.close", watch.mine.id, wg)
            cursor.execute(SEED, (*row, task, None, None, None, "{}"))

    def answered(**more: Any) -> tuple[list[int], int | None, str | None]:
        with watch.hub.pool.connection() as connection, connection.transaction():
            page = list_audit(
                connection,
                UUID(watch.mine.id),
                UUID(watch.member.id),
                filters={"task": UUID(task), **more},
                before=None,
                limit=50,
                window=Window(),
                counted_task=True,
            )
        return [row["seq"] for row in page["rows"]], page.get("total"), page["next_before"]

    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    assert answered(wg=wgs[0]) == answered(actor=member) == ([], None, query.encode_before(BASE + 1))
    monkeypatch.setattr(walk, "PAGE_SECONDS", 0)
    assert answered(wg=wgs[0]) == answered(actor=member) == ([BASE], 1, None)
    rows, total, following = answered()
    assert (rows, total) == ([], None)
    assert following is not None


def test_an_admin_gets_the_total_of_a_task_in_many_workgroups_from_the_rows_asked_for(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The oldest row of a task lies in one workgroup, `TARGET_SCAN` newer ones in others. While the rows name at most
    `RANGES` workgroups the newest ones decide, and they do not settle how many lie in the first one. With one more the
    request goes down the rows asked for, however much time is left, and names their number when it reaches their end or
    finds more than `TASK_MAX`. When its time ends before that, `total` is absent, also behind a full page."""
    wgs, first = [UUID(new_id()) for _ in range(walk.RANGES + 1)], BASE + 1000
    admit(watch, owner, wgs, [])
    few, many = new_id(), new_id()
    with owner.cursor() as cursor:
        for task, base, others in ((few, BASE, wgs[1:-1]), (many, first, wgs[1:])):
            for n in range(TARGET_SCAN + 1):
                wg = others[n % len(others)] if n else wgs[0]
                row = (base + n, watch.now(), watch.admin.id, "user", "task.close", watch.mine.id, wg, task)
                cursor.execute(SEED, (*row, None, None, None, "{}"))
    newest = [first + TARGET_SCAN - n for n in range(50)]

    def answered(task: str, **more: Any) -> tuple[list[int], int | None, str | None]:
        with watch.hub.pool.connection() as connection, connection.transaction():
            page = list_audit(
                connection,
                UUID(watch.mine.id),
                UUID(watch.admin.id),
                filters={"task": UUID(task), **more},
                before=None,
                limit=50,
                window=Window(),
                counted_task=True,
            )
        return [row["seq"] for row in page["rows"]], page.get("total"), page["next_before"]

    for seconds in (60, 0):
        monkeypatch.setattr(walk, "PAGE_SECONDS", seconds)
        assert answered(few, wg=wgs[0]) == ([], None, query.encode_before(BASE + 1))
        assert answered(few, action="wg.archive") == ([], None, query.encode_before(BASE + 1))
        assert answered(many, wg=wgs[0]) == ([first], 1, None)
        assert answered(many, action="wg.archive") == ([], 0, None)
        assert answered(many) == (newest, query.TASK_MAX + 1, query.encode_before(newest[-1]))
    monkeypatch.setattr(walk, "PLACE", 1)
    monkeypatch.setattr(walk, "PLACES", 60)  # the one step reads 60 rows: more than the page, fewer than a total says
    assert answered(many) == (newest, None, query.encode_before(newest[-1]))


@pytest.mark.usefixtures("crowded")
def test_the_totals_of_a_member_of_many_workgroups_are_never_wrong(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first page of a task with its total holds the newest rows of the task over all readable workgroups, and a
    history is counted over all of them. No total is named only when the bounded number of entries does not settle
    it, or when the time of the request has passed: then the pages hold the same rows."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    scene, member = Crowd(watch, owner), watch.member.id
    filters, table = scene.filters(), owner.execute(READ).fetchall()
    mine = [row for row in table if row[4] == UUID(watch.mine.id)]
    mine = [row for row in mine if row[5] in scene.readable or row[2] == UUID(member)]
    settled = {True: 0, False: 0}
    for task in filters["task"]:
        newest = {row[0] for row in [row for row in mine if row[6] == task][: query.TARGET_SCAN]}
        for more in ({}, *({name: value} for name in ("wg", "actor", "action") for value in filters[name])):
            asked, totals = {"task": task, **more}, list[int | None]()
            expected = scene.expected(table, member, asked, Window())
            assert walked(scene, member, asked, Window(), 7, totals=totals)[0] == expected, asked
            unsettled = len(newest) == query.TARGET_SCAN and len(newest & {*expected}) <= query.TASK_MAX
            assert totals == [None if unsettled else min(len(expected), query.TASK_MAX + 1)], asked
            settled[not unsettled] += 1
    assert min(settled.values()) > 5, settled
    history = {True: 0, False: 0}
    for target in filters["target"]:
        rows = [row for row in mine if row[10] == target]
        entries = sum((row[5] in scene.readable) + (row[2] == UUID(member)) for row in rows)
        for window in scene.windows():
            asked = {"action": query.HISTORY, "target": target}
            total = total_of(watch, member, asked, window)
            right = min(len(scene.expected(table, member, asked, window)), query.HISTORY_MAX + 1)
            assert total in ({right} if entries <= query.HISTORY_SCAN else {right, None}), (asked, window)
            history[total is not None] += 1
    assert min(history.values()) > 3, history
    monkeypatch.setattr(walk, "PAGE_SECONDS", 0)
    asked, totals = {"task": filters["task"][0]}, list[int | None]()
    assert walked(scene, member, asked, Window(), 7, totals=totals)[0] == scene.expected(table, member, asked, Window())
    assert totals == [None]
    assert total_of(watch, member, {"action": query.HISTORY, "target": scene.targets[1]}, Window()) is None


def total_of(watch: Watch, user: str, asked: dict[str, Any], window: Window) -> int | None:
    """The `total` of the first page of a history."""
    org = UUID(watch.mine.id)
    with watch.hub.pool.connection() as connection, connection.transaction():
        page = list_audit(connection, org, UUID(user), filters=asked, before=None, limit=5, window=window, paged=True)
    total: int | None = page.get("total")
    return total


class Explained:
    """A connection that also explains each statement over the audit before it runs it: `read` holds per statement the
    index entries and rows it read and how many ranges it opened."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.read = list[tuple[int, int, str]]()

    def transaction(self) -> AbstractContextManager[Any]:
        return self.connection.transaction()

    def execute(self, statement: str, params: Any = None) -> Any:
        if "FROM hub.audit " in statement:
            lines = self.connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", params).fetchall()
            plan = lines[0][0][0]["Plan"]
            self.read.append((sum(entries for _index, entries in scans(plan)), opened(plan), statement))
        return self.connection.execute(statement, params)


def opened(found: dict[str, Any]) -> int:
    """How often the scans of `hub.audit` below a plan began anew, each with a search in its index."""
    own = int(found["Actual Loops"]) if found.get("Relation Name") == "audit" else 0
    return own + sum(opened(part) for part in found.get("Plans", ()))


CROWD = """
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, detail, prev_hash, hash)
SELECT 1000000 + n, %(now)s - (%(count)s - n) * %(step)s * interval '1 second', %(actor)s, 'user', 'operation.accepted',
  'ok', %(org)s, (%(wgs)s::uuid[])[1 + n %% cardinality(%(wgs)s::uuid[])], %(task)s, '{}'::jsonb, repeat('a', 64),
  repeat('b', 64)
FROM generate_series(1, %(count)s) n
"""


def crowd_page(
    watch: Watch,
    owner: psycopg.Connection[Any],
    rows: int,
    limit: int,
    *,
    total: bool = False,
    days: int | None = None,
    action: str | None = None,
) -> tuple[dict[str, Any], list[tuple[int, int, str]], int]:
    """The first page of a member of 1,000 workgroups with `rows` rows each, what its statements read, and the newest
    `seq`; with `total` that of the task all rows belong to, with `days` that of the day so long ago, of rows a minute
    apart, with `action` that of the filter."""
    wgs, task = [UUID(new_id()) for _ in range(1000)], UUID(new_id())
    admit(watch, owner, wgs, wgs)
    count = 1000 * rows
    now = watch.now()
    values = {"now": now, "count": count, "actor": watch.admin.id, "org": watch.mine.id, "wgs": wgs}
    owner.execute(CROWD, {**values, "task": task, "step": 1 if days is None else 60})
    owner.execute(FOLD)
    owner.execute("ANALYZE hub.audit")
    window = Window()
    if days is not None:
        window = Window(now - timedelta(days=days), now - timedelta(days=days - 1))
    with watch.hub.pool.connection() as connection, connection.transaction():
        explained = Explained(connection)
        page = list_audit(
            explained,  # type: ignore[arg-type]
            UUID(watch.mine.id),
            UUID(watch.member.id),
            filters={"task": task} if total else {} if action is None else {"action": action},
            before=None,
            limit=limit,
            window=window,
            counted_task=total,
        )
    for entries, ranges, statement in explained.read:
        assert ranges <= walk.OPENED + 1, statement  # and the one search of a statement that opens no range
        assert entries <= walk.ENTRIES, (entries, statement)
    return page, explained.read, BASE + count


def test_the_first_step_of_a_member_of_a_thousand_workgroups_keeps_its_budget(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """20 rows in each of 1,000 workgroups and `limit=1`: no statement reads more than the 1,000 entries of a first
    step, and the page no more than these, the newest entry of each range twice and its rows."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    page, read, newest = crowd_page(watch, owner, 20, 1)
    assert ([row["seq"] for row in page["rows"]], decode_before(page["next_before"])) == ([newest], newest)
    assert max(entries for entries, _ranges, _statement in read) <= walk.FIRST_ENTRIES
    assert 1000 < sum(entries for entries, _ranges, _statement in read) <= 1000 + walk.FIRST_ENTRIES + walk.ROWS_MIN + 5


def test_an_action_of_a_thousand_workgroups_probes_no_range_twice(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The probe that finds the action in a workgroup names its newest row as well: per workgroup that one and the one
    that finds no further action, and the ranges of the first step."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    page, read, newest = crowd_page(watch, owner, 5, 1, action="operation.accepted")
    assert [row["seq"] for row in page["rows"]] == [newest]
    assert 2000 <= sum(ranges for _entries, ranges, _statement in read) <= 2000 + walk.RANGES + walk.ROWS_MIN + 5


OWN = """
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, detail, prev_hash, hash)
SELECT 1000000 + n, CASE WHEN n <= %(wgs_count)s THEN %(old)s ELSE %(now)s END,
  CASE WHEN n <= %(wgs_count)s THEN %(admin)s::uuid ELSE %(member)s::uuid END, 'user', 'task.close', 'ok', %(org)s,
  (%(wgs)s::uuid[])[n], '{}', repeat('a', 64), repeat('b', 64)
FROM generate_series(1, %(wgs_count)s + 5000) n
"""


@pytest.mark.parametrize(("workgroups", "most"), [(walk.RANGES - 1, 8), (walk.RANGES + 50, 20)])
def test_own_actions_newer_than_an_old_window_are_passed_in_a_few_steps(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, workgroups: int, most: int
) -> None:
    """5,000 own actions outside of the readable workgroups lie above a day long ago, on which each workgroup has one
    row: the ranges of the workgroups, which have nothing there, take no part of the steps that pass them."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    wgs, now = [UUID(new_id()) for _ in range(workgroups)], watch.now()
    admit(watch, owner, wgs, wgs)
    people = {"admin": watch.admin.id, "member": watch.member.id, "org": watch.mine.id}
    old = now - timedelta(days=60)
    owner.execute(OWN, {**people, "wgs": wgs, "wgs_count": workgroups, "old": old, "now": now})
    owner.execute(FOLD)
    owner.execute("ANALYZE hub.audit")
    with watch.hub.pool.connection() as connection, connection.transaction():
        explained = Explained(connection)
        page = list_audit(
            explained,  # type: ignore[arg-type]
            UUID(watch.mine.id),
            UUID(watch.member.id),
            filters={},
            before=None,
            limit=200,
            window=Window(old - timedelta(hours=1), old + timedelta(hours=1)),
        )
    assert [row["seq"] for row in page["rows"]] == list(range(BASE + workgroups, BASE, -1))
    assert page["next_before"] is None
    steps = [statement for _entries, _ranges, statement in explained.read if " AS run, k.place" in statement]
    assert len(steps) <= most, len(steps)


@pytest.mark.parametrize("workgroups", [100, 1000])
def test_the_total_of_a_history_counts_from_its_newest_rows(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, workgroups: int
) -> None:
    """A member of 100 or more workgroups; the first has 5,001 old rows of the history, the last 1,001 new ones, all of
    somebody else. In a window of the new ones the total is named, since the newest 5,000 rows settle it, in one before
    all rows it is not, and one statement counts no more than these and the next entry of each range."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    wgs, now = [UUID(new_id()) for _ in range(workgroups - 1)], watch.now()
    admit(watch, owner, wgs, wgs)
    wgs = sorted([*wgs, UUID(watch.mine.default_wg)])
    owner.execute(
        "INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, target_id, detail,"
        "  prev_hash, hash) SELECT 1000000 + n, CASE WHEN n <= 5001 THEN %(now)s - interval '10 days' ELSE %(now)s END,"
        f"  %(admin)s, 'user', '{query.HISTORY}', 'ok', %(org)s, CASE WHEN n <= 5001 THEN %(first)s ELSE %(last)s END,"
        "  'T', '{}', repeat('a', 64), repeat('b', 64) FROM generate_series(1, 6002) n",
        {"now": now, "admin": watch.admin.id, "org": watch.mine.id, "first": wgs[0], "last": wgs[-1]},
    )
    owner.execute("ANALYZE hub.audit")
    asked = {"action": query.HISTORY, "target": "T"}
    recent, before_all = Window(since=now - timedelta(days=5)), Window(before=now - timedelta(days=20))
    for window, total in ((recent, 1001), (before_all, None)):
        with watch.hub.pool.connection() as connection, connection.transaction():
            explained = Explained(connection)
            page = list_audit(
                explained,  # type: ignore[arg-type]
                UUID(watch.mine.id),
                UUID(watch.member.id),
                filters=asked,
                before=None,
                limit=1,
                window=window,
                paged=True,
            )
        assert page.get("total") == total
        read = [entries for entries, _ranges, statement in explained.read if "WITH passed" in statement]
        assert len(read) == 1
        assert read[0] <= query.HISTORY_SCAN + walk.RANGES + 2


@pytest.mark.usefixtures("crowded")
def test_a_history_over_too_many_workgroups_for_one_statement_is_counted_from_its_newest_rows(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """20 workgroups with a row each in turns, where one statement merges five: the total is right while the newest rows
    settle it, whichever workgroups hold them, and missing only when they do not."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    wgs, now = [UUID(new_id()) for _ in range(20)], watch.now().replace(microsecond=0)
    admit(watch, owner, wgs, wgs)
    with owner.cursor() as cursor:
        for n in range(60):  # a row an hour, the newest last
            at, where = now - timedelta(hours=59 - n), (None, None, None, "T", "{}")
            cursor.execute(SEED, (BASE + n, at, None, "user", query.HISTORY, watch.mine.id, wgs[n * 7 % 20], *where))
    asked, member, found = {"action": query.HISTORY, "target": "T"}, UUID(watch.member.id), dict[int, int | None]()
    for hours in (5, 12, 15, 16, 24, 60):
        window = Window(since=now - timedelta(hours=hours - 1))
        with watch.hub.pool.connection() as connection, connection.transaction():
            org = UUID(watch.mine.id)
            page = list_audit(connection, org, member, filters=asked, before=None, limit=1, window=window, paged=True)
        found[hours] = page.get("total")
    assert (query.HISTORY_SCAN, query.HISTORY_MAX) == (25, 15)
    assert {found[hours] for hours in (16, 24, 60)} == {16}  # more than a total says are among the newest rows
    assert all(found[hours] in (None, hours) for hours in (5, 12, 15)), found  # the newest 25 of 60 do not settle these


@pytest.mark.parametrize("reader", ["admin", "member", "member of 150 workgroups"])
@pytest.mark.parametrize("rows", [query.HISTORY_SCAN - 1, query.HISTORY_SCAN, query.HISTORY_SCAN + 1])
def test_only_the_newest_rows_of_a_history_count_for_its_total(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, rows: int, reader: str
) -> None:
    """A history of 4,999, 5,000 and 5,001 rows, with `from`, with `to` and with both: up to 5,000 rows every total is
    named, behind them only 1001 when the newest 5,000 alone hold that many, whatever the row after them is."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    wgs, now = [UUID(watch.mine.default_wg)], watch.now().replace(microsecond=0)
    if reader == "member of 150 workgroups":
        wgs = [UUID(new_id()) for _ in range(150)]
        admit(watch, owner, wgs, wgs)
    owner.execute(
        "INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, target_id, detail,"
        "  prev_hash, hash) SELECT 1000000 + n, %(now)s - (%(rows)s - n) * interval '1 minute', %(admin)s, 'user',"
        f"  '{query.HISTORY}', 'ok', %(org)s, (%(wgs)s::uuid[])[1 + n %% cardinality(%(wgs)s::uuid[])], 'T', '{{}}',"
        "  repeat('a', 64), repeat('b', 64) FROM generate_series(1, %(rows)s) n",
        {"now": now, "rows": rows, "admin": watch.admin.id, "org": watch.mine.id, "wgs": wgs},
    )
    owner.execute("ANALYZE hub.audit")

    def at(number: int) -> datetime:
        """When the row `number` was written, from 1 on for the oldest."""
        return now - timedelta(minutes=rows - number)

    kept = [(1, last) for last in (1, 2, 1000, 1001, 1002)]
    kept += [(rows - count + 1, rows) for count in (1, 1000, 1001, 1002)]
    kept += [(2, 2), (2, 1001), (2, 1002), (3, 1002)]
    user = watch.admin.id if reader == "admin" else watch.member.id
    for first, last in kept:
        window = Window(
            since=None if first == 1 else at(first), before=None if last == rows else at(last) + timedelta(seconds=1)
        )
        newest = last - max(first, rows - query.HISTORY_SCAN + 1) + 1
        total: int | None = min(last - first + 1, query.HISTORY_MAX + 1)
        if rows > query.HISTORY_SCAN and newest <= query.HISTORY_MAX:
            total = None
        assert total_of(watch, user, {"action": query.HISTORY, "target": "T"}, window) == total, (first, last)


def test_a_row_found_in_a_cut_day_is_not_looked_for_again(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One row in the window on its first day, and 5,000 newer ones behind it on its last day, as many as one search
    passes: only the last day is searched again."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    noon = watch.now().replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=3)
    org, searched, jump = UUID(new_id()), list[list[date]](), walk.jump_statement
    owner.execute(
        "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, detail, prev_hash, hash)"
        " SELECT 1000000 + n, %(noon)s + CASE WHEN n = 0 THEN interval '1 hour'"
        "   ELSE interval '1 day' + n * interval '1 second' END, 'user', 'task.close', 'ok', %(org)s, '{}',"
        "   repeat('a', 64), repeat('b', 64) FROM generate_series(0, 5000) n",
        {"noon": noon, "org": org},
    )

    def jumped(
        asked: walk.Asked, first: date, last: date, at: int, cut: dict[date, int], **known: Any
    ) -> tuple[str, dict[str, Any]]:
        searched.append(sorted(cut))
        return jump(asked, first, last, at, cut, **known)

    monkeypatch.setattr(walk, "jump_statement", jumped)
    asked = walk.Asked(org, {}, noon, noon + timedelta(days=1), ["org_id = %s"], [org])
    with watch.hub.pool.connection() as connection:
        page = walk.page(connection, asked, at=SEQ_MAX, limit=10, columns=COLUMNS, key=KEY)
    assert [record[0] for record in page.records] == [BASE]
    days = [noon.date(), noon.date() + timedelta(days=1)]
    assert searched == [days, days[1:]]


def test_the_total_of_a_task_over_a_thousand_workgroups_keeps_its_budget(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """250 rows of the task in each of 1,000 workgroups: the newest 250 of them are found without reading 250 of
    each."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    page, read, newest = crowd_page(watch, owner, 250, 50, total=True)
    assert [row["seq"] for row in page["rows"]] == list(range(newest, newest - 50, -1))
    assert page["total"] == query.TASK_MAX + 1
    assert 1000 < sum(entries for entries, _ranges, _statement in read) <= 6 * walk.ENTRIES + 2 * query.UNSEEN_ROWS


def test_an_old_day_of_a_thousand_workgroups_is_found_by_their_counts(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A day ten days ago of 1,000 workgroups with a row in most hours: the page is full without reading the 13,000 rows
    behind that day."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    page, read, newest = crowd_page(watch, owner, 20, 100, days=10)
    last = newest - 9 * 24 * 60 - 1  # the first minute behind the window is not of it
    assert [row["seq"] for row in page["rows"]] == list(range(last, last - 100, -1))
    assert sum(entries for entries, _ranges, _statement in read) <= 1000 + 2 * 1000 + 2 * walk.ENTRIES


def test_no_entry_at_the_edge_of_a_window_is_read_twice(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An admin's window from noon to the next noon with 5,000 rows on its first day before it, as many on its last day
    behind it and none inside: each of them is passed once."""
    monkeypatch.setattr(walk, "PAGE_SECONDS", 60)
    noon = watch.now().replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=3)
    owner.execute(
        "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, detail, prev_hash, hash)"
        " SELECT 1000000 + n, CASE WHEN n <= 5000 THEN %(noon)s - (5001 - n) * interval '1 second'"
        "   ELSE %(noon)s + interval '1 day' + (n - 5000) * interval '1 second' END, 'user', 'task.close', 'ok',"
        "   %(org)s, '{}', repeat('a', 64), repeat('b', 64) FROM generate_series(1, 10000) n",
        {"noon": noon, "org": watch.mine.id},
    )
    owner.execute("ANALYZE hub.audit")
    with watch.hub.pool.connection() as connection, connection.transaction():
        explained = Explained(connection)
        page = list_audit(
            explained,  # type: ignore[arg-type]
            UUID(watch.mine.id),
            UUID(watch.admin.id),
            filters={},
            before=None,
            limit=10,
            window=Window(noon, noon + timedelta(days=1)),
        )
    assert (page["rows"], page["next_before"]) == ([], None)
    read = sum(entries for entries, _ranges, _statement in explained.read)
    assert 2 * walk.EDGE <= read <= 2 * walk.EDGE + walk.DAYS
