"""E-87 / ADR-1191 for the totals and first pages of #2893: `GET /v1/tasks/{task}/operations`, `GET /v1/whiteboards`
(without a filter and by organization, workgroup, level and task), `GET /v1/orgs/{org}/topics/work` with `all=true`,
`GET /v1/orgs/{org}/issue-types` and `GET /v1/orgs/{org}/resolutions` within 100 ms, each single request and each
statement, at volume.

The volume, seeded as marked fixture setup (`tests/platform/hub/statement_budget.py`): `TASKS` further tasks with
`PER_TASK` operations each and `OWN` of the measured task, `ENTRIES` whiteboard entries of every level, a quarter of
them of the measured task, `TOPICS` topics named by `NAMINGS` events each among as many other events of the
organization, and the most own types and resolutions an organization stores. The figures go to the job summary and to
the log.

Marked `timing`: CI runs it without the coverage tracer (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from functools import partial
from typing import Any

import pytest

from agent_hub.http import timing
from agent_hub.operations import read as operations
from agent_hub.whiteboards import read as whiteboards
from agent_hub.workflows import store
from agent_hub.workitems.store import STORED_TYPES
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
OWNERS = frozenset({OPERATIONS, WHITEBOARDS, TOPICS_ALL, TYPES, RESOLUTIONS})
RUNS = 20
TASKS, PER_TASK, OWN = 20_000, 5, 12_000
ENTRIES = 60_000
TOPICS, NAMINGS = 5_000, 2
SEEDED = ("hub.task", "hub.operation", "hub.whiteboard_entry", "hub.event", "hub.issue_type", "hub.resolution")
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
_ENTRIES = (
    "INSERT INTO hub.whiteboard_entry (id, org_id, level, wg_id, task_id, author_id, created_event_id, latest_event_id,"
    f" created_at, updated_at) SELECT {_ID.format(prefix='01940002', number='i')}::uuid, %(org)s, l.level,"
    " CASE WHEN l.level <> 'org' THEN %(wg)s::uuid END, CASE WHEN l.level = 'task' THEN %(task)s::uuid END, %(owner)s,"
    f" e.id, e.id, %(t0)s::timestamptz - i * interval '1 second', %(t0)s FROM generate_series(1, %(entries)s) i"
    " CROSS JOIN LATERAL (SELECT CASE i %% 4 WHEN 0 THEN 'org' WHEN 1 THEN 'task' ELSE 'workgroup' END AS level) l"
    f" CROSS JOIN LATERAL (SELECT {_ID.format(prefix='01940001', number='i')}::uuid AS id) e"
)
_TOPIC_EVENTS = _EVENT.format(
    scope="%(org)s::uuid",
    event=V7,
    level="'org'",
    wg="NULL",
    kind="CASE WHEN i %% 2 = 0 THEN 'topic.profile' ELSE 'label.profile' END",
    ref=_ID.format(prefix="01940003", number="(i / 2) %% %(topics)s"),
    source="generate_series(1, %(topics)s * %(namings)s * 2) i",
)
_TYPES = (
    f"INSERT INTO hub.issue_type (id, org_id, level, icon, created_by, created_at) SELECT {V7}, %(org)s, 'standard',"
    " 'bug', %(owner)s, %(t0)s FROM generate_series(1, %(types)s)"
)
_RESOLUTIONS = (
    f"INSERT INTO hub.resolution (id, org_id, position, created_by, created_at) SELECT {V7}, %(org)s, i / 3,"
    " %(owner)s, %(t0)s FROM generate_series(1, %(resolutions)s) i"
)


@pytest.fixture
def busy(desk: Desk, migrated_db: HubDatabase) -> str:
    """The measured task, beside the volume of the module docstring."""
    task = capture(desk)
    values: dict[str, Any] = {
        "org": desk.org,
        "wg": desk.wg,
        "owner": desk.scene.writer.id,
        "task": task,
        "t0": desk.hub.clock(),
        "tasks": TASKS,
        "per": PER_TASK,
        "own": OWN,
        "entries": ENTRIES,
        "topics": TOPICS,
        "namings": NAMINGS,
        "types": STORED_TYPES,
        "resolutions": store.STORED_RESOLUTIONS,
    }
    seeds = (_TASKS, _OPERATIONS, _ENTRY_EVENTS, _ENTRIES, _TOPIC_EVENTS, _TYPES, _RESOLUTIONS)
    with statement_budget.fixture_setup("busy"), desk.hub.pool.connection() as connection, connection.transaction():
        for statement in seeds:
            connection.execute(statement, values)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the timed calls
    return task


@pytest.mark.timing
def test_the_totals_and_first_pages_answer_within_100_ms_at_volume(
    desk: Desk, busy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser, org = desk.scene.reader.browser, desk.org
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    clock = Clock()

    def get(name: str, path: str, **params: str) -> dict[str, Any]:
        return clock(name, partial(browser.get, path, params={"limit": "10", **params}))

    filters = {
        "no filter": {},
        "an organization": {"org": org},
        "the level org": {"org": org, "level": "org"},
        "a workgroup": {"wg": desk.wg},
        "a task": {"task": busy},
    }
    for _run in range(RUNS):
        path = f"/v1/tasks/{busy}/operations"
        first = get(f"{OPERATIONS} ten", path)
        assert (len(first["operations"]), first["total"]) == (10, operations.TOTAL_MAX)
        get(f"{OPERATIONS} next page", path, limit="200", before=first["next_before"])
        for name, chosen in filters.items():
            listed = get(f"{WHITEBOARDS} {name}", "/v1/whiteboards", **chosen)
            assert (len(listed["entries"]), listed["total"]) == (10, whiteboards.TOTAL_MAX)
        topics = get(f"{TOPICS_ALL} ten", f"/v1/orgs/{org}/topics/work", all="true")
        assert (len(topics["topics"]), topics["total"]) == (10, TOPICS)
        last = topics["topics"][-1]["topic_id"]
        get(f"{TOPICS_ALL} next page", f"/v1/orgs/{org}/topics/work", all="true", limit="200", before=last)
        assert get(f"{TYPES} ten", f"/v1/orgs/{org}/issue-types")["total"] == STORED_TYPES
        assert get(f"{RESOLUTIONS} ten", f"/v1/orgs/{org}/resolutions")["total"] == store.STORED_RESOLUTIONS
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
