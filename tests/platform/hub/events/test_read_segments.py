"""ADR-1191: a page of events is read in segments (`agent_hub.events.read`, "Segments").

- Whatever the filter, the direction, the limit and the size of a segment, the pages together hold exactly the matching
  events in order, each once, against a plain filter of the stored rows.
- That holds as well where a stretch of the scope holds no event the read serves: events of other kinds, or positions
  whose rows a cleanup removed.
- A page ends once its time is over, says so (`short`) and names where the next one goes on; it always holds an event.
- No statement reads an event of another kind, with the plan for its values and with the generic plan, on a table where
  the kind asked for is rare; and the search of many kinds reads one entry per kind and one per event.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import product
from typing import Any, cast
from uuid import uuid4

import psycopg
import pytest

from agent_hub.device.pull import WG_KINDS
from agent_hub.events import read
from tests.platform.hub.events.support import Scene

SCOPE, OTHER = uuid4(), uuid4()
TASKS = (uuid4(), uuid4())
SESSIONS = (uuid4(), uuid4())
REFS = (str(uuid4()), str(uuid4()))
ROWS = 400
FILL = """
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind,
  kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at)
SELECT s.scope, n, gen_random_uuid(), 'wg', s.scope, s.scope, (%(tasks)s::uuid[])[1 + n %% 3],
  (%(sessions)s::uuid[])[1 + n %% 5], s.scope, 'device', (%(kinds)s::text[])[1 + n %% cardinality(%(kinds)s::text[])],
  CASE WHEN n %% %(step)s = 0 THEN (%(refs)s::text[])[1 + n / %(step)s %% 2] ELSE '' END,
  %(first)s + n / %(epoch)s, now(), 0, '{}', convert_to(repeat('c', 10 + n %% 9), 'UTF8'),
  convert_to(repeat('z', 64), 'UTF8'), 10 + n %% 9, now()
FROM unnest(%(scopes)s::uuid[]) AS s(scope) CROSS JOIN generate_series(1, %(rows)s) AS n
WHERE (%(kinds)s::text[])[1 + n %% cardinality(%(kinds)s::text[])] IS NOT NULL
"""
HEADS = """
INSERT INTO hub.scope_head (scope_id, scope, seq) SELECT s.scope, 'wg', %(rows)s
FROM unnest(%(scopes)s::uuid[]) AS s(scope) ON CONFLICT (scope_id) DO UPDATE SET seq = excluded.seq
"""
PLAIN = {"tasks": [], "sessions": [], "refs": [], "step": 10**6, "first": 1, "epoch": 10**6}
"""`FILL` without a task, a session or a `ref`, all of one epoch."""
MIXED = ["session.tool", "prompt", "session.hook", "task.meta", "browser.action", "session.output", "operation.params"]
FILTERS: tuple[dict[str, Any], ...] = (
    {},
    {"kinds": {"prompt"}},
    {"kinds": {"task.meta", "operation.params", "whiteboard.entry"}},
    {"kinds": {"browser.action", "prompt"}},
    {"kinds": set(MIXED)},
    {"kinds": {*read.MASS_KINDS, "prompt"}},
    {"kinds": set()},
    {"task": TASKS[0]},
    {"task": TASKS[1], "kinds": {"task.meta", "prompt"}},
    {"session": SESSIONS[0]},
    {"session": SESSIONS[1], "kinds": {"session.output", "browser.action"}},
    {"session": SESSIONS[0], "task": TASKS[0]},
    {"ref": REFS[0]},
    {"ref": REFS[1], "kinds": {"operation.params", "prompt"}, "task": TASKS[1]},
    {"ref": REFS[0], "session": SESSIONS[0]},
    {"ref": REFS[1], "session": SESSIONS[1], "kinds": {"operation.params", "prompt"}},
    {"min_epoch": 3},
    {"min_epoch": 3, "kinds": {"prompt", "task.meta"}},
    {"min_epoch": 3, "kinds": {"prompt", "task.meta"}, "any_epoch_kinds": {"task.meta"}},
    {"min_epoch": 3, "session": SESSIONS[1]},
    {"min_epoch": 3, "kinds": {*read.MASS_KINDS, "prompt"}, "any_epoch_kinds": {"prompt"}},
)


def layout(owner: psycopg.Connection[Any], scope: Any, kinds: list[str | None]) -> None:
    """The scope with an event of `kinds[n - 1]` at each position `n`, none where that is None; its head is the last
    position, as after a cleanup."""
    given = {**PLAIN, "scopes": [scope], "kinds": [kinds[-1], *kinds[:-1]], "rows": len(kinds)}
    owner.execute(FILL, given)
    owner.execute(HEADS, given)


@pytest.fixture
def filled(scene: Scene, owner: psycopg.Connection[Any]) -> Iterator[psycopg.Connection[Any]]:
    """A connection of the hub's pool; two scopes with `ROWS` events each of every kind of `MIXED`, two tasks, two
    sessions, two `ref`s and four epochs."""
    given = {
        "scopes": [SCOPE, OTHER],
        "tasks": list(TASKS),
        "sessions": list(SESSIONS),
        "refs": list(REFS),
        "kinds": MIXED,
        "rows": ROWS,
        "step": 2,
        "first": 1,
        "epoch": ROWS // 4 + 1,
    }
    owner.execute(FILL, given)
    owner.execute(HEADS, given)
    owner.execute("ANALYZE hub.event")
    with scene.world.hub.pool.connection() as connection:
        yield connection


def _expected(connection: Any, query: dict[str, Any]) -> list[int]:
    """The matching positions in ascending order, by a plain filter of every row of the scope."""
    rows = connection.execute(
        "SELECT scope_seq, kind, task_id, session_id, ref, epoch FROM hub.event WHERE scope_id = %s ORDER BY scope_seq",
        (SCOPE,),
    ).fetchall()
    kinds = query.get("kinds")
    found = []
    for seq, kind, task, session, ref, epoch in rows:
        if (kind == "browser.action") if kinds is None else (kind not in kinds):
            continue
        if any(name in query and query[name] != value for name, value in (("task", task), ("session", session))):
            continue
        if query.get("ref", ref) != ref:
            continue
        if epoch < query.get("min_epoch", 1) and kind not in query.get("any_epoch_kinds", ()):
            continue
        found.append(int(seq))
    return found


def _pages(connection: Any, query: dict[str, Any], limit: int, *, backwards: bool, **bounds: Any) -> list[list[int]]:
    """Every page of the query up to its end, each with the checks a page always holds."""
    pages: list[list[int]] = []
    place: dict[str, Any] = {"before": 10**12} if backwards else {"after": 0}
    while True:
        page = read.read_events(connection, SCOPE, limit=limit, **place, **query, **bounds)
        seqs = [item["scope_seq"] for item in page.events]
        further = page.next_before if backwards else page.next_after
        assert (page.next_after if backwards else page.next_before) is None
        assert len(seqs) <= limit
        assert page.short == (further is not None and len(seqs) < limit)
        assert page.to_json().get("short", False) == page.short
        pages.append(seqs)
        if further is None:
            return pages
        assert further == seqs[-1]
        place = {"before" if backwards else "after": further}


@pytest.mark.parametrize("query", FILTERS, ids=lambda query: " ".join(query) or "all")
def test_the_pages_hold_every_matching_event_once(
    filled: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, query: dict[str, Any]
) -> None:
    monkeypatch.setattr(read, "clock", lambda: 0.0)
    expected = _expected(filled, query)
    assert bool(expected) == (query.get("kinds") != set())
    for segment, limit, backwards in product((1, 3, read.SEGMENT_EVENTS), (1, 7, 50, 51, 1000), (False, True)):
        if (segment, limit) == (1, 1000):  # one statement per event: covered by the smaller limits
            continue
        monkeypatch.setattr(read, "SEGMENT_EVENTS", segment)
        monkeypatch.setattr(read, "WINDOW_EVENTS", segment)
        monkeypatch.setattr(read, "WINDOW", 2 * segment)
        pages = _pages(filled, query, limit, backwards=backwards)
        assert [seq for page in pages for seq in page] == (expected[::-1] if backwards else expected)
        assert all(len(page) == limit for page in pages[:-1])


def test_the_bytes_of_a_segment_bound_no_page(filled: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Small segments in bytes: more statements, the same page; the page's own bound ends it where it says."""
    monkeypatch.setattr(read, "clock", lambda: 0.0)
    query = {"kinds": {"prompt", "task.meta"}}
    expected = _expected(filled, query)
    monkeypatch.setattr(read, "SEGMENT_BYTES", 200)
    assert _pages(filled, query, 1000, backwards=False) == [expected]
    whole = read.read_events(filled, SCOPE, limit=1000, **cast(Any, query))
    pages = _pages(filled, query, 1000, backwards=True, max_bytes=whole.size // 3)
    assert [seq for page in pages for seq in page] == expected[::-1]
    assert len(pages) in (3, 4)


def test_a_page_ends_when_its_time_is_over(filled: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """The clock passes `PAGE_SECONDS` after each segment: one segment a page, `short` while more follow, no event lost;
    a page whose time was over before it began still serves its first segment."""
    now = iter(range(10**6))
    monkeypatch.setattr(read, "clock", lambda: float(next(now)))
    expected = _expected(filled, {})
    pages = _pages(filled, {}, 1000, backwards=False)
    assert [seq for page in pages for seq in page] == expected
    assert {len(page) for page in pages[:-1]} == {read.WINDOW_EVENTS}
    page = read.read_events(filled, SCOPE, limit=1000, until=-1.0)
    assert (len(page.events), page.short) == (read.WINDOW_EVENTS, True)
    # a page that is full where its time ends is not short
    page = read.read_events(filled, SCOPE, limit=read.WINDOW_EVENTS, until=-1.0)
    last = expected[read.WINDOW_EVENTS - 1]
    assert (len(page.events), page.short, page.next_after) == (read.WINDOW_EVENTS, False, last)
    # the statements of a kind's events are smaller
    page = read.read_events(filled, SCOPE, limit=1000, until=-1.0, kinds={"prompt"})
    assert (len(page.events), page.short) == (read.SEGMENT_EVENTS, True)


class Counted:
    """A connection that counts its statements."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements = 0

    def execute(self, query: str, params: Any = None) -> Any:
        self.statements += 1
        return self.connection.execute(query, params)


def test_a_window_without_a_match_is_followed_by_the_search_per_kind(
    scene: Scene, owner: psycopg.Connection[Any]
) -> None:
    """One prompt behind 999 watched events: the first window holds no match, the next statement jumps to the prompt, so
    a page never walks a long stretch of events it does not serve; nor does it end empty with events left, also when its
    time is over: the device pull would take the scope for read to its end."""
    layout(owner, SCOPE, [*["browser.action"] * 999, "prompt", *["browser.action"] * 999])
    with scene.world.hub.pool.connection() as connection:
        for place in ({"after": 0}, {"before": 10**12}):
            counted = Counted(connection)
            page = read.read_events(cast(Any, counted), SCOPE, until=-1.0, **cast(Any, place))
            assert ([item["scope_seq"] for item in page.events], page.short, page.head) == ([1000], False, 1999)
            assert counted.statements == 3  # the head, the window and the search per kind
        page = read.read_events(connection, SCOPE, after=1000, until=-1.0)
        assert (page.events, page.next_after) == ([], None)


STRETCHES: dict[str, list[str | None]] = {
    "no match before": [*["browser.action"] * 999, "prompt", *["ci.check"] * 999],
    "few matches before": [*["prompt"] * 10, *["browser.action"] * 290, *["prompt"] * 100],
    "one segment before": [*["prompt"] * 50, *["ci.check"] * 250, *["prompt"] * 50],
    "one window before": [*["prompt"] * 200, *["browser.action"] * 200, *["prompt"] * 200],
    "removed rows": [*["prompt"] * 30, *[None] * 700, *["prompt"] * 30],
    "removed at both ends": [*[None] * 300, "prompt", *[None] * 150, "prompt", *["browser.action"] * 60, *[None] * 300],
    "one match in each window": ["prompt" if n % 190 == 0 else "browser.action" for n in range(1000)],
}
"""Scopes in which a window of positions holds no, one or a few events a read serves while others follow behind it."""


@pytest.mark.parametrize("kinds", [None, WG_KINDS], ids=["every kind", "the device pull"])
@pytest.mark.parametrize("name", STRETCHES)
def test_no_event_behind_a_stretch_without_a_match_is_lost(
    scene: Scene, owner: psycopg.Connection[Any], name: str, kinds: frozenset[str] | None
) -> None:
    """The end of a window is not the end of the scope: whatever lies between, a page names a next one while a matching
    event follows and only then, and holds one, in both directions, also once its time is over."""
    layout(owner, SCOPE, STRETCHES[name])
    query: dict[str, Any] = {} if kinds is None else {"kinds": kinds}
    with scene.world.hub.pool.connection() as connection:
        expected = _expected(connection, query)
        for limit, backwards, until in product((1, 50, 100, 101, 200, 1000), (False, True), (-1.0, 10.0**12)):
            pages = _pages(connection, query, limit, backwards=backwards, until=until)
            assert [seq for page in pages for seq in page] == (expected[::-1] if backwards else expected)
            assert all(pages)


def test_a_session_position_of_another_scope_serves_nothing_else(
    scene: Scene, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One session with events in two scopes at the same positions: where the other scope holds an event that matches,
    this scope's own one is of another kind or of an older epoch, and is not served for it."""
    monkeypatch.setattr(read, "clock", lambda: 0.0)
    given = {**PLAIN, "sessions": [SESSIONS[0]] * 5, "rows": 120, "epoch": 41}
    own, other = ["session.output", "browser.action", "prompt"], ["browser.action", "session.output", "session.output"]
    owner.execute(FILL, {**given, "scopes": [SCOPE], "kinds": own})
    owner.execute(FILL, {**given, "scopes": [OTHER], "kinds": other, "first": 9})
    owner.execute(HEADS, {**given, "scopes": [SCOPE, OTHER]})
    queries: tuple[dict[str, Any], ...] = (
        {"kinds": {"session.output"}},
        {},
        {"kinds": {"session.output"}, "min_epoch": 2},
        {"kinds": {"session.output", "prompt"}, "min_epoch": 2, "any_epoch_kinds": {"prompt"}},
    )
    with scene.world.hub.pool.connection() as connection:
        for query, backwards in product(queries, (False, True)):
            asked = {"session": SESSIONS[0], **query}
            expected = _expected(connection, asked)
            assert expected
            for limit in (7, 1000):
                pages = _pages(connection, asked, limit, backwards=backwards)
                assert [seq for page in pages for seq in page] == (expected[::-1] if backwards else expected)


class Planned:
    """A connection that keeps the executed plan of every segment as one tree of nodes."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.nodes: list[dict[str, Any]] = []
        self.entries: list[tuple[int, int]] = []
        """Per search by kind, the entries it read of the index of its filter and the most it may read: the next one of
        each kind, and one more for each position it found."""

    def _walk(self, node: dict[str, Any]) -> None:
        self.nodes.append(node)
        for child in node.get("Plans", ()):
            self._walk(child)

    def execute(self, query: str, params: Any = None) -> Any:
        if not isinstance(params, dict):  # the scope's head, no segment
            return self.connection.execute(query, params)
        # `PREPARE` and `EXECUTE`: only so `plan_cache_mode` decides the plan (not in an `EXPLAIN` with values)
        used = [name for name in params if f"%({name})s" in query]
        numbered = re.sub(r"%\((\w+)\)s", lambda found: f"${used.index(found.group(1)) + 1}", query)
        self.connection.execute(f"PREPARE segment AS {numbered}", prepare=False)
        text = psycopg.ClientCursor(self.connection).mogrify(
            f"EXPLAIN (ANALYZE, FORMAT JSON) EXECUTE segment ({', '.join(['%s'] * len(used))})",
            [params[name] for name in used],
        )
        begun = len(self.nodes)
        self._walk(self.connection.execute(text, prepare=False).fetchone()[0][0]["Plan"])
        self.connection.execute("DEALLOCATE segment", prepare=False)  # never `ALL`: the driver prepares its own
        if "kind0" in params:
            scans = [node for node in self.nodes[begun:] if node.get("Index Name", "event_pkey") != "event_pkey"]
            read_of_index = sum(int(node["Actual Rows"] * node["Actual Loops"]) for node in scans)
            self.entries.append((read_of_index, len(params["kinds"]) + params["count"]))
        return self.connection.execute(query, params, prepare=False)


def test_positions_of_a_session_that_do_not_match_are_passed_over(
    filled: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The positions of a session come from an index without its scope and task: those that do not match are passed over
    and none is served twice, and a page that passed only those ends in time, empty, and names where the next one goes
    on."""
    monkeypatch.setattr(read, "clock", lambda: 0.0)
    query = {"session": SESSIONS[0], "task": TASKS[0]}
    expected = _expected(filled, query)
    monkeypatch.setattr(read, "SEGMENT_EVENTS", 1)
    page = read.read_events(filled, SCOPE, limit=5, until=-1.0, **cast(Any, query))
    assert (page.events, page.short) == ([], True)
    assert page.next_after is not None
    assert page.next_after < expected[0]
    rest = read.read_events(filled, SCOPE, after=page.next_after, limit=1000, **cast(Any, query))
    assert [item["scope_seq"] for item in rest.events] == expected


RARE: tuple[tuple[dict[str, Any], str], ...] = (
    ({"kinds": {"task.meta"}}, "event_scope_kind"),
    ({"kinds": {"task.meta", "whiteboard.entry"}, "min_epoch": 1}, "event_scope_kind"),
    ({"kinds": {"task.meta"}, "min_epoch": 2}, "event_scope_kind"),
    ({"kinds": {"task.meta"}, "task": TASKS[0]}, "event_task_kind"),
    ({"kinds": {"task.meta", "operation.params"}, "task": TASKS[0]}, "event_task_kind"),
    ({"kinds": {"task.meta"}, "session": SESSIONS[0]}, "event_session_kind"),
    ({"kinds": {"task.meta"}, "ref": REFS[0], "task": TASKS[0]}, "event_kind_ref"),
    ({"ref": REFS[0]}, "event_kind_ref"),
    ({"ref": REFS[0], "session": SESSIONS[0]}, "event_kind_ref"),
    ({"kinds": {"task.meta"}, "ref": REFS[0], "session": SESSIONS[0]}, "event_kind_ref"),
    ({"task": TASKS[0]}, "event_task_kind"),
    ({"session": SESSIONS[0]}, "event_session_kind"),
    ({"kinds": read.KINDS - {"session.tool"}}, "event_scope_kind"),
    ({}, "event_pkey"),
    ({"kinds": {*read.MASS_KINDS, "prompt"}, "min_epoch": 2}, "event_pkey"),
)


@pytest.mark.parametrize("mode", ["force_custom_plan", "force_generic_plan"])
def test_no_statement_reads_an_event_of_another_kind(
    scene: Scene, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """One `task.meta` in 500 events: the positions come from the index of the filter, which holds the kind before the
    position, so a statement reads at most the rows of its segment and the one behind it, per kind, and drops only rows
    beyond the segment's end. A search of many kinds is merged, so it reads one entry per kind and one per event, not
    a segment of each kind (on rows no VACUUM has seen each entry reads the table as well,
    `tests/platform/hub/device/test_event_pages_timing.py`). A read of nearly every kind reads at most the rows of its
    window."""
    monkeypatch.setattr(read, "clock", lambda: 0.0)
    kinds = ["task.meta"] + ["session.tool"] * 499
    given: dict[str, Any] = {"tasks": [TASKS[0]] * 3, "sessions": [SESSIONS[0]] * 5, "refs": list(REFS), "kinds": kinds}
    given |= {"scopes": [SCOPE], "rows": 40_000, "step": 500, "first": 2, "epoch": 10**6}
    owner.execute(FILL, given)
    owner.execute(HEADS, given)
    owner.execute("VACUUM (ANALYZE) hub.event")
    with scene.world.hub.pool.connection() as connection:
        connection.execute(f"SET plan_cache_mode = {mode}")
        try:
            for (query, index), backwards in product(RARE, (False, True)):
                planned = Planned(connection)
                place = {"before": 10**12} if backwards else {"after": 0}
                read.read_events(cast(Any, planned), SCOPE, limit=60, **cast(Any, place), **query)
                nodes = [node for node in planned.nodes if node.get("Relation Name") != "scope_head"]
                used = {node["Index Name"] for node in nodes if "Index Name" in node}
                if index == "event_pkey":  # a window: its positions bound the rows of either index
                    assert used <= {"event_pkey", "event_scope_kind"}, (query, used)
                else:
                    assert index in used <= {index, "event_pkey"}, (query, used)  # the found rows by their position
                assert index == "event_pkey" or planned.entries, query
                assert index == "event_kind_ref" or all(count <= bound for count, bound in planned.entries), (
                    query,
                    planned.entries,
                )
                most = read.WINDOW if index == "event_pkey" else read.SEGMENT_EVENTS + 1
                asked = len(query.get("kinds", read.KINDS))
                for node in nodes:
                    assert node["Node Type"] != "Seq Scan", (query, node)
                    assert "Bitmap" not in node["Node Type"] or index in ("event_kind_ref", "event_pkey"), (query, node)
                    if "Index Name" in node:
                        passed = node.get("Rows Removed by Filter", 0)
                        assert node["Actual Rows"] + passed <= most, (query, node)
                        assert node["Actual Loops"] <= max(asked, read.SEGMENT_EVENTS + 1), (query, node)
                        assert passed == 0 or index == "event_pkey", (query, node)
        finally:
            connection.execute("RESET plan_cache_mode")
