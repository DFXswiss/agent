"""E-87 / ADR-1191 for the totals and pages of #2893: `GET /v1/tasks/{task}/operations`, `GET /v1/whiteboards` (without
a filter, by organization, workgroup, level and task, for a reader of many workgroups and one of a single workgroup),
`GET /v1/orgs/{org}/topics/work` with `all=true`, `GET /v1/orgs/{org}/issue-types`, `GET /v1/orgs/{org}/resolutions`
and `GET /v1/orgs/{org}/topics/{topic}/types` within the maximum, each single request and each statement, at volume: the
first, a later and the last page.

The volume, seeded as marked fixture setup (`tests/platform/hub/statement_budget.py`): `TASKS` further tasks with
`PER_TASK` operations each and `OWN` of the measured task; `ENTRIES` whiteboard entries of every level, half of those
below the org level in the measured workgroup and the others in `WORKGROUPS` further ones the reader reads, of which
one holds only a few of the oldest; `TOPICS` topics named by `NAMINGS` events each among as many other events of the
organization; and the most own types and resolutions an organization stores, every type in the list of one topic. The
figures go to the job summary and to the log.

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from functools import partial
from typing import Any

import pytest

from agent_hub.device.tasks import encode_cursor
from agent_hub.http import timing
from agent_hub.operations import read as operations
from agent_hub.whiteboards import read as whiteboards
from agent_hub.workflows import store
from agent_hub.workitems.codes import BUILT_IN
from agent_hub.workitems.store import STORED_TYPES, TOPIC_TYPES_MAX
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.test_task_todos_timing import BOUND_MS, V7, Clock
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import capture

OPERATIONS = "GET /v1/tasks/{task}/operations"
WHITEBOARDS = "GET /v1/whiteboards"
TOPICS_ALL = "GET /v1/orgs/{org}/topics/work"
TYPES = "GET /v1/orgs/{org}/issue-types"
RESOLUTIONS = "GET /v1/orgs/{org}/resolutions"
TOPIC_TYPES = "GET /v1/orgs/{org}/topics/{topic}/types"
OWNERS = frozenset({OPERATIONS, WHITEBOARDS, TOPICS_ALL, TYPES, RESOLUTIONS, TOPIC_TYPES})
RUNS = 20
TASKS, PER_TASK, OWN = 20_000, 5, 12_000
ENTRIES, WORKGROUPS, SPARSE = 100_000, 40, 100
"""Of the last `SPARSE` entries, the oldest, those outside the measured workgroup are all of the first further one."""
TOPICS, NAMINGS = 10_000, 6
TOPIC = f"01940003-0000-7000-8000-{10:012d}"
"""The topic with ten older ones; its list holds every type a list can hold."""
SEEDED = (
    *("hub.wg", "hub.wg_access", "hub.task", "hub.operation", "hub.whiteboard_entry", "hub.event"),
    *("hub.issue_type", "hub.resolution", "hub.topic_type"),
)
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number)"
    f" SELECT {V7}, %(org)s, %(wg)s, %(owner)s, 'idle', %(t0)s, %(t0)s, %(t0)s,"
    " (SELECT coalesce(max(number), 0) FROM hub.task WHERE org_id = %(org)s) + i FROM generate_series(1, %(tasks)s) i"
)
_OPERATIONS = (
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)"
    f" SELECT {V7}, t.org_id, t.wg_id, t.id, t.id, t.id, t.owner_id, 'github.push', 'succeeded',"
    " %(t0)s::timestamptz - i * interval '1 second' FROM hub.task t CROSS JOIN LATERAL"
    " generate_series(1, CASE WHEN t.id = %(task)s THEN %(own)s ELSE %(per)s END) i WHERE t.wg_id = %(wg)s"
)
_EVENT = (
    "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref, epoch,"
    " ts, lh, header_text, ct, sig, size, received_at) SELECT {scope},"
    " (SELECT coalesce(max(scope_seq), 0) FROM hub.event WHERE scope_id = {scope}) + i,"
    " {event}, {level}, %(org)s, {wg}, %(owner)s, 'user', {kind}, {ref}, 1, %(t0)s, 0,"
    " repeat('h', 400), decode(repeat('ab', 300), 'hex'), decode(repeat('00', 64), 'hex'), 300, %(t0)s FROM {source}"
)
_ID = "('{prefix}-0000-7000-8000-' || lpad(({number})::text, 12, '0'))"
_ENTRY_EVENTS = _EVENT.format(
    scope="%(wg)s::uuid",
    event=_ID.format(prefix="01940001", number="i") + "::uuid",
    level="'wg'",
    wg="%(wg)s::uuid",
    kind="'whiteboard.entry'",
    ref=_ID.format(prefix="01940002", number="i"),
    source="generate_series(1, %(entries)s) i",
)
_WORKGROUPS = (
    "INSERT INTO hub.wg (id, org_id, is_default, created_seq)"
    f" SELECT {_ID.format(prefix='01940004', number='i')}::uuid, %(org)s, false, 1 FROM generate_series(1, %(wgs)s) i"
)
_ACCESS = (
    "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)"
    f" SELECT {_ID.format(prefix='01940004', number='i')}::uuid, %(reader)s, 'read', 1"
    " FROM generate_series(1, %(wgs)s) i"
)
_ELSEWHERE = _ID.format(
    prefix="01940004", number="CASE WHEN i > %(entries)s - %(sparse)s THEN 1 ELSE 2 + i / 8 %% (%(wgs)s - 1) END"
)
"""The further workgroup of an entry."""
_ENTRIES = (
    "INSERT INTO hub.whiteboard_entry (id, org_id, level, wg_id, task_id, author_id, created_event_id, latest_event_id,"
    f" created_at, updated_at) SELECT {_ID.format(prefix='01940002', number='i')}::uuid, %(org)s, l.level,"
    f" CASE WHEN l.level = 'org' THEN NULL WHEN l.own THEN %(wg)s::uuid ELSE {_ELSEWHERE}::uuid END,"
    " CASE WHEN l.level <> 'task' THEN NULL WHEN l.own THEN %(task)s::uuid"
    f" ELSE {_ID.format(prefix='01940005', number='i %% 500')}::uuid END, %(owner)s,"
    f" e.id, e.id, %(t0)s::timestamptz - i * interval '1 second', %(t0)s FROM generate_series(1, %(entries)s) i"
    " CROSS JOIN LATERAL (SELECT CASE i %% 4 WHEN 0 THEN 'org' WHEN 1 THEN 'task' ELSE 'workgroup' END AS level,"
    " i %% 8 < 4 AS own) l"
    f" CROSS JOIN LATERAL (SELECT {_ID.format(prefix='01940001', number='i')}::uuid AS id) e"
)
_TOPIC_EVENTS = _EVENT.format(
    scope="%(org)s::uuid",
    event=V7,
    level="'org'",
    wg="NULL",
    kind="CASE WHEN i %% 2 = 0 THEN 'topic.profile' ELSE 'label.profile' END",
    ref=_ID.format(prefix="01940003", number="(i / 2) %% %(topics)s"),
    source="generate_series(1, %(topics)s::integer * %(namings)s * 2) i",
)
_TYPES = (
    f"INSERT INTO hub.issue_type (id, org_id, level, icon, created_by, created_at) SELECT {V7}, %(org)s, 'standard',"
    " 'bug', %(owner)s, %(t0)s FROM generate_series(1, %(types)s)"
)
_TOPIC_TYPES = (
    "INSERT INTO hub.topic_type (id, topic_id, org_id, issue_type, type_id, position)"
    f" SELECT {V7}, %(topic)s, %(org)s, l.code, l.own, row_number() OVER () FROM"
    " (SELECT unnest(%(built_in)s::text[]) AS code, NULL::uuid AS own UNION ALL"
    " SELECT 'custom', id FROM hub.issue_type WHERE org_id = %(org)s) l"
)
_RESOLUTIONS = (
    f"INSERT INTO hub.resolution (id, org_id, position, created_by, created_at) SELECT {V7}, %(org)s, i / 3,"
    " %(owner)s, %(t0)s FROM generate_series(1, %(resolutions)s) i"
)


@pytest.fixture
def busy(desk: Desk, migrated_db: HubDatabase) -> tuple[str, str]:
    """The measured task and one without an entry, beside the volume of the module docstring. Both are captured before
    the seed: its events take the next places of the workgroup without the hub, so no request appends one after it."""
    task, empty = capture(desk), capture(desk)
    values: dict[str, Any] = {
        "org": desk.org,
        "wg": desk.wg,
        "owner": desk.scene.writer.id,
        "reader": desk.scene.reader.id,
        "task": task,
        "t0": desk.hub.clock(),
        "tasks": TASKS,
        "per": PER_TASK,
        "own": OWN,
        "entries": ENTRIES,
        "wgs": WORKGROUPS,
        "sparse": SPARSE,
        "topics": TOPICS,
        "namings": NAMINGS,
        "types": STORED_TYPES,
        "resolutions": store.STORED_RESOLUTIONS,
        "topic": TOPIC,
        "built_in": list(BUILT_IN),
    }
    seeds = (
        *(_WORKGROUPS, _ACCESS, _TASKS, _OPERATIONS, _ENTRY_EVENTS, _ENTRIES),
        *(_TOPIC_EVENTS, _TYPES, _TOPIC_TYPES, _RESOLUTIONS),
    )
    with statement_budget.fixture_setup("busy"), desk.hub.pool.connection() as connection, connection.transaction():
        for statement in seeds:
            connection.execute(statement, values)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the timed calls
    return task, empty


def _last_cursor(desk: Desk, table: str, where: str, *params: object) -> str:
    """The cursor of the page of the ten oldest rows `where` selects (both lists name a row by its time and its ID)."""
    ((at, row),) = desk.rows(
        f"SELECT created_at, id FROM hub.{table} WHERE {where} ORDER BY created_at, id OFFSET 10 LIMIT 1", *params
    )
    return encode_cursor(at, row)


@pytest.mark.timing
def test_the_totals_and_pages_answer_within_the_maximum_at_volume(
    desk: Desk, busy: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    org, (task, empty) = desk.org, busy
    # the reader reads every workgroup of the seed, the writer the measured one alone
    many, single = desk.scene.reader.browser, desk.scene.writer.browser
    sparse = f"01940004-0000-7000-8000-{1:012d}"
    full = whiteboards.TOTAL_MAX
    lists: dict[str, tuple[Any, dict[str, str], int]] = {
        "no filter": (many, {}, full),
        "an organization": (many, {"org": org}, full),
        "the level org": (many, {"org": org, "level": "org"}, full),
        "the level workgroup": (many, {"level": "workgroup"}, full),
        "the level task": (many, {"level": "task"}, full),
        "a workgroup": (many, {"wg": desk.wg}, full),
        "a task": (many, {"task": task}, full),
        "one workgroup, no filter": (single, {}, full),
        "one workgroup, the level workgroup": (single, {"level": "workgroup"}, full),
        "one workgroup, the level task": (single, {"level": "task"}, full),
    }
    oldest = {
        "no filter": _last_cursor(desk, "whiteboard_entry", "org_id = %s", org),
        "the level workgroup": _last_cursor(desk, "whiteboard_entry", "level = 'workgroup'"),
        "the level task": _last_cursor(desk, "whiteboard_entry", "level = 'task'"),
        "a workgroup": _last_cursor(desk, "whiteboard_entry", "wg_id = %s", desk.wg),
        "a task": _last_cursor(desk, "whiteboard_entry", "task_id = %s", task),
    }
    oldest_operations = _last_cursor(desk, "operation", "task_id = %s", task)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    clock = Clock()

    def get(name: str, path: str, browser: Any = many, **params: str) -> dict[str, Any]:
        return clock(name, partial(browser.get, path, params={"limit": "10", **params}))

    for _run in range(RUNS):
        desk.hub.clock.advance(5)  # refills the request budget of the session key (`agent_hub.http.limits`)
        path = f"/v1/tasks/{task}/operations"
        first = get(f"{OPERATIONS} ten", path)
        assert (len(first["operations"]), first["total"]) == (10, operations.TOTAL_MAX)
        get(f"{OPERATIONS} next page", path, limit="200", before=first["next_before"])
        last = get(f"{OPERATIONS} last page", path, before=oldest_operations)
        assert (len(last["operations"]), last["next_before"]) == (10, None)
        for name, (browser, chosen, total) in lists.items():
            path = "/v1/whiteboards"
            listed = get(f"{WHITEBOARDS} {name}", path, browser, **chosen)
            assert (len(listed["entries"]), listed["total"]) == (10, total), name
            after = {**chosen, "limit": "200", "before": listed["next_before"]}
            later = get(f"{WHITEBOARDS} {name}, next page", path, browser, **after)
            assert (len(later["entries"]), later["total"]) == (200, total), name
            if name in oldest:
                last = get(f"{WHITEBOARDS} {name}, last page", path, browser, **chosen, before=oldest[name])
                assert (len(last["entries"]), last["next_before"], last["total"]) == (10, None, total), name
        few = get(f"{WHITEBOARDS} a workgroup of few entries", "/v1/whiteboards", wg=sparse)
        assert len(few["entries"]) == 10 < few["total"] < SPARSE
        none = get(f"{WHITEBOARDS} a task without an entry", "/v1/whiteboards", task=empty)
        assert none == {"entries": [], "next_before": None, "total": 0}
        path = f"/v1/orgs/{org}/topics/work"
        topics = get(f"{TOPICS_ALL} ten", path, all="true")
        assert (len(topics["topics"]), topics["total"]) == (10, store.TOPICS_TOTAL_MAX)
        after = {"all": "true", "limit": "200", "before": topics["topics"][-1]["topic_id"]}
        assert len(get(f"{TOPICS_ALL} next page", path, **after)["topics"]) == 200
        last = get(f"{TOPICS_ALL} last page", path, all="true", before=TOPIC)
        assert (len(last["topics"]), last["total"]) == (10, store.TOPICS_TOTAL_MAX)
        assert get(f"{TYPES} ten", f"/v1/orgs/{org}/issue-types")["total"] == STORED_TYPES
        assert get(f"{RESOLUTIONS} ten", f"/v1/orgs/{org}/resolutions")["total"] == store.STORED_RESOLUTIONS
        offered = get(f"{TOPIC_TYPES} ten", f"/v1/orgs/{org}/topics/{TOPIC}/types")["topic"]
        assert (len(offered["types"]), offered["offered"]) == (10, TOPIC_TYPES_MAX)
    _report_and_judge(clock, figures)


def _report_and_judge(clock: Clock, figures: timing.Timings) -> None:
    """The figures of every request and of the longest statement of each call to the log and the job summary; then none
    of them may lie over the bound."""
    statements = [kept for kept in figures.snapshot().statements if kept.owner in OWNERS]
    assert {kept.owner for kept in statements} == OWNERS
    lines = [
        f"E-87 {call}: {len(ms)} requests, slowest {max(ms):.1f} ms, median {sorted(ms)[len(ms) // 2]:.1f} ms"
        for call, ms in sorted(clock.ms.items())
    ]
    for owner in sorted(OWNERS):
        longest = max((kept for kept in statements if kept.owner == owner), key=lambda kept: kept.largest)
        lines.append(f"E-87 {owner}: longest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
    for line in lines:
        print(line)  # `pytest -s`
        job_summary(line)
    over = {call: max(ms) for call, ms in clock.ms.items() if max(ms) > BOUND_MS}
    assert not over, over
    slow = [kept for kept in statements if kept.largest * 1000 > BOUND_MS]
    assert not slow, slow
