"""E-87 / ADR-1191 for the lists of sessions (#2892): `GET /v1/tasks/{task}/sessions` (first page of ten and of 200, the
one after it, the last one, the sessions one session started) and `GET /v1/orgs/{org}/session-starts` (without
parameters, a page of ten, the one after it, the one after the pins, one from the middle and the last one) within
the maximum, each single request and each statement, at volume.

The volume, seeded as marked fixture setup (`tests/platform/hub/statement_budget.py`): `OPEN` open and `CLOSED` closed
tasks of the scene's workgroup, a few of them closed within the day, each with `PER_TASK` sessions, an attention
record per open one, `PINS` pins of the reader and one task whose main session started `OWN` sessions, each of which
started `CHILDREN` more. The main session is the oldest one, so only the last page counts its children. The rows are
written by the database's superuser with `session_replication_role = replica`, so no trigger runs for them: the
triggers of `hub.task` write the organization's counter once per row, which in one transaction costs more with every
row. The figures go to the job summary and to the log.

Every single request is timed at the hub, the first one included (`HubTime`, ADR-1191 section 2): from the request
handed to the application to the last byte of its answer. The time around the call of the test client is not the hub's:
the client checks each answer against its contract, several hundred milliseconds for the first page of 200 tasks.

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

import httpx
import pytest

from agent_hub.attention.read import DONE_WINDOW
from agent_hub.device.tasks import encode_cursor
from agent_hub.http import timing
from agent_hub.sessions import of_task
from agent_hub.sessions import starts as read
from tests.platform.hub import statement_budget
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.test_task_todos_timing import BOUND_MS, V7, Clock
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.starts.support import session, task

SESSIONS = "GET /v1/tasks/{task}/sessions"
STARTS = "GET /v1/orgs/{org}/session-starts"
RUNS = 20
OPEN, CLOSED = 10_000, 50_000
PER_TASK = 2
OWN = 12_000
CHILDREN = 2
PINS = 30
SEEDED = ("hub.task", "hub.session", "hub.task_attention", "hub.task_pin")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, status, closed_at, created_at, state_at, status_at,"
    f" last_activity_at, number, rank) SELECT {V7}, %(org)s, %(wg)s, %(owner)s,"
    " CASE WHEN i <= %(open)s THEN 'working' ELSE 'closed' END,"
    " CASE WHEN i <= %(open)s THEN 'inProgress' ELSE 'completed' END,"
    " CASE WHEN i > %(open)s THEN %(t0)s::timestamptz - (i - %(open)s) * interval '10 minutes' END,"
    " %(t0)s::timestamptz - i * interval '10 minutes', %(t0)s::timestamptz - i * interval '1 minute',"
    " %(t0)s::timestamptz - i * interval '1 minute', %(t0)s::timestamptz - i * interval '1 minute', n.last + i,"
    " hub.rank_head(i) FROM generate_series(1, %(open)s + %(closed)s) i,"
    " (SELECT coalesce(max(number), 0) AS last FROM hub.task WHERE org_id = %(org)s) n"
)
_MAINS = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, model_id, created_at)"
    f" SELECT {V7}, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'stopped', 'model-' || p, t.created_at"
    " FROM hub.task t CROSS JOIN generate_series(1, %(per)s) p WHERE t.wg_id = %(wg)s AND t.id <> %(task)s"
)
_OWN = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, agent_path, state,"
    f" model_id, created_at) SELECT {V7}, %(task)s, %(org)s, %(wg)s, %(owner)s, %(main)s, 1, i::text, 'stopped',"
    " 'model-1', %(t0)s::timestamptz + i * interval '1 second' FROM generate_series(1, %(own)s) i"
)
_CHILDREN = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, agent_path, state,"
    f" model_id, created_at) SELECT {V7}, s.task_id, s.org_id, s.wg_id, s.owner_id, s.id, 2, s.agent_path || '.' || c,"
    " 'stopped', 'model-2', s.created_at + c * interval '100 milliseconds' FROM hub.session s"
    " CROSS JOIN generate_series(1, %(children)s) c WHERE s.parent_session_id = %(main)s"
)
_RECORDS = (
    "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,"
    " subagents_active, updated_at) SELECT t.id, t.org_id, t.wg_id, t.owner_id, 'working', 'working', t.created_at, 1,"
    " 0, 0, t.created_at FROM hub.task t WHERE t.wg_id = %(wg)s AND t.state = 'working' AND t.id <> %(task)s"
)
_PINS = (
    "INSERT INTO hub.task_pin (id, user_id, task_id, org_id, pinned_at)"
    f" SELECT {V7}, %(reader)s, t.id, t.org_id, %(t0)s FROM (SELECT id, org_id FROM hub.task"
    " WHERE wg_id = %(wg)s AND id <> %(task)s ORDER BY last_activity_at LIMIT %(pins)s) t"
)
_OLDEST = "SELECT created_at, id FROM hub.session WHERE task_id = %s ORDER BY created_at, id OFFSET %s LIMIT 1"
_LISTED = (
    "SELECT last_activity_at, id FROM hub.task WHERE wg_id = %s AND (closed_at IS NULL OR closed_at >= %s)"
    " ORDER BY last_activity_at, id OFFSET %s LIMIT 1"
)
"""The task without a pin that so many tasks of the start tree come after."""
Get = Callable[..., Callable[[], httpx.Response]]


class HubClock(Clock):
    """`Clock` with the time of each request at the hub."""

    def __init__(self, hub: HubTime) -> None:
        super().__init__()
        self.hub = hub

    def time(self, name: str, call: Callable[[], Any]) -> Any:
        """The answer of `call`, which is one request, its time at the hub kept under `name`."""
        before = len(self.hub.seconds)
        found = call()
        (seconds,) = self.hub.seconds[before:]
        self.ms[name].append(seconds * 1000)
        return found


@dataclass(frozen=True)
class Busy:
    """The task whose main session started `OWN` sessions, and cursors that no walk from the first page has to reach."""

    task: str
    main: str
    oldest: str
    """Before the ten oldest sessions of the task."""
    middle: str
    """Before `OPEN // 2` tasks of the start tree."""
    end: str
    """Before the last ten tasks of the start tree."""


@pytest.fixture
def busy(situation: Situation, migrated_db: HubDatabase) -> Busy:
    """The volume of the module docstring."""
    created = task(situation)
    main = session(situation, created)
    values: dict[str, Any] = {
        "org": situation.desk.org,
        "wg": situation.desk.wg,
        "owner": situation.scene.writer.id,
        "reader": situation.scene.reader.id,
        "task": created,
        "main": main,
        "t0": situation.hub.clock(),
        "open": OPEN,
        "closed": CLOSED,
        "per": PER_TASK,
        "own": OWN,
        "children": CHILDREN,
        "pins": PINS,
    }
    with statement_budget.fixture_setup("busy"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for statement in (_TASKS, _MAINS, _OWN, _CHILDREN, _RECORDS, _PINS):
            admin.execute(statement, values)
        oldest = admin.execute(_OLDEST, (created, 10)).fetchone()
        since = situation.hub.clock() - DONE_WINDOW
        places = [admin.execute(_LISTED, (situation.desk.wg, since, left)).fetchone() for left in (OPEN // 2, 10)]
    assert oldest is not None
    middle, end = (read.encode_place((None, *place)) for place in places if place is not None)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the timed calls
    return Busy(created, main, encode_cursor(*oldest), middle, end)


def _time_sessions(clock: Clock, get: Get, busy: Busy) -> None:
    """One run over the pages of the sessions of the busy task."""
    ten = clock(f"{SESSIONS} ten", get(limit="10"))
    assert (len(ten["sessions"]), ten["total"]) == (10, of_task.TOTAL_MAX)
    assert {item["children"] for item in ten["sessions"]} == {0, CHILDREN}
    full = clock(f"{SESSIONS} full page", get(limit=str(of_task.LIST_MAX)))
    after = clock(f"{SESSIONS} next page", get(limit=str(of_task.LIST_MAX), before=full["next_before"]))
    assert len(after["sessions"]) == of_task.LIST_MAX
    last = clock(f"{SESSIONS} last page", get(limit="10", before=busy.oldest))
    assert (len(last["sessions"]), last["next_before"], last["total"]) == (10, None, of_task.TOTAL_MAX)
    oldest = last["sessions"][-1]
    assert (oldest["session"]["session_id"], oldest["children"]) == (busy.main, of_task.CHILDREN_MAX)
    started = clock(f"{SESSIONS} of a parent", get(limit="10", parent=busy.main))
    assert (len(started["sessions"]), started["total"]) == (10, of_task.TOTAL_MAX)
    assert {item["children"] for item in started["sessions"]} == {CHILDREN}


def _time_tree(clock: Clock, get: Get, busy: Busy, pins: str) -> None:
    """One run over the pages of the start tree; `pins` is the cursor of the last pinned task."""
    whole = clock(f"{STARTS} without parameters", get())
    assert len(whole["tasks"]) == read.TASKS_MAX
    assert (whole["more"], whole["total"]) == (read.COUNT_MAX, read.COUNT_MAX)
    first = clock(f"{STARTS} ten", get(limit="10"))
    second = clock(f"{STARTS} next ten", get(limit="10", before=first["next_before"]))
    listed = [row["task"]["task_id"] for row in whole["tasks"]]
    assert [row["task"]["task_id"] for row in first["tasks"] + second["tasks"]] == listed[:20]
    unpinned = clock(f"{STARTS} ten after the pins", get(limit="10", before=pins))
    assert [row["task"]["task_id"] for row in unpinned["tasks"]] == listed[PINS : PINS + 10]
    assert {row["pinned_at"] for row in unpinned["tasks"]} == {None}
    deep = clock(f"{STARTS} ten from the middle", get(limit="10", before=busy.middle))
    assert (len(deep["tasks"]), deep["next_before"] is None) == (10, False)
    last = clock(f"{STARTS} last page", get(limit="10", before=busy.end))
    assert (len(last["tasks"]), last["more"], last["next_before"]) == (10, 0, None)
    assert {page["total"] for page in (first, second, unpinned, deep, last)} == {whole["total"]}


def _report_and_judge(clock: Clock, figures: timing.Timings) -> None:
    """The figures in the log and the job summary, then every request and every statement held to the bound."""
    statements = [kept for kept in figures.snapshot().statements if kept.owner in {SESSIONS, STARTS}]
    assert {kept.owner for kept in statements} == {SESSIONS, STARTS}
    lines = [
        f"E-87 {call}: {len(ms)} requests, slowest {max(ms):.1f} ms, median {sorted(ms)[len(ms) // 2]:.1f} ms"
        for call, ms in sorted(clock.ms.items())
    ]
    for owner in (SESSIONS, STARTS):
        longest = max((kept for kept in statements if kept.owner == owner), key=lambda kept: kept.largest)
        lines.append(f"E-87 {owner}: longest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
    for line in lines:
        print(line)  # `pytest -s`
        job_summary(line)
    over = {call: max(ms) for call, ms in clock.ms.items() if max(ms) > BOUND_MS}
    assert not over, over
    slow = [kept for kept in statements if kept.largest * 1000 > BOUND_MS]
    assert not slow, slow


@pytest.mark.timing
def test_the_lists_of_sessions_answer_within_the_maximum_at_volume(
    situation: Situation, busy: Busy, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = situation.scene.reader.browser

    def of(path: str) -> Get:
        return lambda **params: partial(browser.get, path, params=params)

    sessions, tree = of(f"/v1/tasks/{busy.task}/sessions"), of(f"/v1/orgs/{situation.desk.org}/session-starts")
    pins = tree(limit=str(PINS))().json()["next_before"]
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    stack = situation.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(situation.hub.app, "middleware_stack", hub_time)
    clock = HubClock(hub_time)
    for _run in range(RUNS):
        _time_sessions(clock, sessions, busy)
        _time_tree(clock, tree, busy, pins)
    _report_and_judge(clock, figures)
