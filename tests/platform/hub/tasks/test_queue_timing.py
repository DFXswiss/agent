"""U-HUB-tasks (timing, ADR-1191; #2825, inventory entry docs/platform/hub-call-inventory/V3.md): `GET
/v1/tasks/{task}/queue` answers within the maximum, each single request, and so does each of its statements - the whole
queue as well as a page of it with `limit` and `after`.

The volume, seeded as fixture setup: a task whose main session took `DELIVERED` prompts and has more waiting in its
queue - 1,000, and as many as the call lists without a `limit` (`QUEUE_MAX`), each a test of its own -, all past
`UNDELIVERED_AFTER`, so every entry carries its reason; `OTHERS` further tasks of the workgroup with `DELIVERED` prompts
each; the audit row `event.append` of every prompt, which `via_agent` reads, and `HISTORY` other audit rows of the
measured task. The routing reads every prompt and every step of the task whatever page is asked for. Every single
request is held to the bound - no percentile, no second round (ADR-1191 section 2) -, and the hub's own figures of every
statement of those requests (`agent_hub.http.timing`) as well. The figures go to the job summary of the GitHub Actions
run and are printed for `pytest -s`.

The objects the start built are frozen before the first timed call, as the hub freezes them before it serves (ADR-1300),
and with them what the test itself holds: a full collection would walk them inside a request, which no request of the
served hub pays for."""

from __future__ import annotations

import time
from collections import defaultdict
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.app import freeze_start_heap
from agent_hub.http import limits, maximum, timing
from agent_hub.tasks import queue as task_queue
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import Desk

BOUND_MS = maximum.of_ms("GET /v1/tasks/{task}/queue")
"""ADR-1191 section 1: every call and every statement within the maximum, each single one."""
RUNS = 50
DELIVERED = 1_600
OTHERS = 30
HISTORY = 400_000
STEP_MS = 50
"""The time between two prompts of a task."""
ROUTE = "GET /v1/tasks/{task}/queue"
SEEDED = ("hub.event", "hub.audit", "hub.session_transition")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
_V7 = (
    "(substr(md5(random()::text), 1, 12) || '7' || substr(md5(random()::text), 1, 3) || '8'"
    " || substr(md5(random()::text), 1, 15))::uuid"
)
"""A random UUIDv7-shaped ID per row."""
_PROMPTS = f"""
WITH own AS (
  SELECT * FROM hub.event WHERE task_id = %(task)s AND kind = 'prompt' ORDER BY scope_seq LIMIT 1
), added AS (
  SELECT {_V7} AS id, CASE WHEN o.k = 0 THEN %(task)s::uuid ELSE o.other END AS task_id, n,
    row_number() OVER (ORDER BY n, o.k) AS place
  FROM (SELECT k, {_V7} AS other FROM generate_series(0, %(others)s) k) o
  CROSS JOIN LATERAL generate_series(1, CASE WHEN o.k = 0 THEN %(delivered)s + %(waiting)s ELSE %(delivered)s END) n
)
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind, kind, ref, epoch,
  ts, lh, header_text, ct, sig, size, received_at)
SELECT own.scope_id, head.seq + a.place, a.id, own.scope, own.org_id, own.wg_id, a.task_id, own.author_id,
  own.author_kind, 'prompt', own.ref, own.epoch, %(start)s + a.n * %(step)s, own.lh, own.header_text, own.ct, own.sig,
  own.size, %(start)s + a.n * %(step)s
FROM added a, own JOIN hub.scope_head head ON head.scope_id = own.scope_id
"""
"""The prompts of the measured task and of the others, copies of the task's own first prompt, in the order of time."""
_HEAD = """
UPDATE hub.scope_head h SET seq = (SELECT max(e.scope_seq) FROM hub.event e WHERE e.scope_id = h.scope_id)
WHERE h.scope_id = %(wg)s
"""
_STEPS = """
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)
SELECT %(session)s, s.base + 2 * n - 1 + k, (ARRAY['working', 'idle'])[1 + k],
  %(start)s + n * %(step)s + (1 + k) * %(step)s / 3, %(start)s + n * %(step)s + (1 + k) * %(step)s / 3
FROM (SELECT max(seq) AS base FROM hub.session_transition WHERE session_id = %(session)s) s,
  generate_series(1, %(delivered)s) n, generate_series(0, 1) k
"""
"""The turns of the measured session: each step into `working` follows its prompt before the next one arrives."""
_AUDIT = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, wg_id, task_id, event_id, agent_id, prev_hash, hash)
SELECT s.base + row_number() OVER (), date_trunc('milliseconds', %(start)s::timestamptz), 'user', r.action, 'ok',
  %(org)s, %(wg)s, r.task_id, r.event_id, r.agent_id, repeat('0', 64),
  md5(r.key || 'h') || md5(r.key || 'j')
FROM (SELECT coalesce(max(seq), 1) + 1000000 AS base FROM hub.audit) s, (
  SELECT 'event.append' AS action, e.task_id, e.id AS event_id, e.id::text AS key,
    CASE WHEN e.scope_seq %% 2 = 0 THEN e.author_id END AS agent_id
  FROM hub.event e WHERE e.kind = 'prompt'
  UNION ALL
  SELECT (ARRAY['session.transition', 'session.usage', 'task.fields'])[1 + k %% 3], %(task)s::uuid, NULL, k::text, NULL
  FROM generate_series(1, %(history)s) k
) r
"""
"""Of every prompt its `event.append`, every second one received from the author's agent, and the task's other rows."""


def _seed(desk: Desk, database: HubDatabase, waiting: int) -> str:
    """The measured task with the volume of the module docstring, its device online and its queue of `waiting` prompts
    undelivered."""
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working", "idle")
    step = timedelta(milliseconds=STEP_MS)
    values = {
        "task": task,
        "session": session,
        "org": desk.org,
        "wg": desk.wg,
        "start": desk.hub.clock() + timedelta(seconds=1),
        "step": step,
        "delivered": DELIVERED,
        "waiting": waiting,
        "others": OTHERS,
        "history": HISTORY,
    }
    with database.admin() as admin:
        for statement in (_PROMPTS, _HEAD, _STEPS, _AUDIT):
            admin.execute(statement, values)
    desk.hub.clock.advance(2 + (DELIVERED + waiting) * step.total_seconds())
    desk.hub.clock.advance(task_queue.UNDELIVERED_AFTER.total_seconds())
    desk.online(desk.scene.device)
    return task


@pytest.mark.timing
@pytest.mark.parametrize("waiting", [1_000, task_queue.QUEUE_MAX])
def test_the_queue_and_its_pages_answer_within_the_maximum_at_volume(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, waiting: int
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limit of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    task = _seed(desk, migrated_db, waiting)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    browser = desk.scene.writer.browser
    ms: dict[str, list[float]] = defaultdict(list)

    def read(rows: int, **params: str) -> dict[str, Any]:
        started = time.perf_counter()
        # without the test client's own check of the answer against its contract, which is no work of the hub
        response = browser.get(f"/v1/tasks/{task}/queue", params=params, extensions={"contract": False})
        name = " ".join([ROUTE, *(f"{key}={value}" if key == "limit" else key for key, value in params.items())])
        ms[name].append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200, response.text
        answer = dict(response.json())
        assert (len(answer["prompts"]), answer["total"]) == (rows, waiting)
        assert "truncated" not in answer
        return answer

    whole = read(waiting)  # the warm-up, not measured
    assert {entry["undelivered"]["reason"] for entry in whole["prompts"]} == {"not_taken"}
    assert {entry["via_agent"] for entry in whole["prompts"]} == {True, False}
    ms.clear()
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    freeze_start_heap()
    for _ in range(RUNS):
        assert read(waiting)["next_after"] is None
        first = read(10, limit="10")
        assert read(10, limit="10", after=str(first["next_after"]))["prompts"] == whole["prompts"][10:20]
        read(task_queue.PAGE_MAX, limit=str(task_queue.PAGE_MAX))
        middle = whole["prompts"][waiting // 2]["scope_seq"]
        read(task_queue.PAGE_MAX, limit=str(task_queue.PAGE_MAX), after=str(middle))
    _report(waiting, ms, figures)


def _report(waiting: int, ms: dict[str, list[float]], figures: timing.Timings) -> None:
    """The figures to the job summary and to the log, then every request and every statement of the route held
    to the bound."""
    statements = [kept for kept in figures.snapshot().statements if kept.owner == ROUTE]
    assert statements
    longest = max(statements, key=lambda kept: kept.largest)
    lines = [
        f"E-87 {call}, {waiting} waiting: {len(took)} requests, slowest {max(took):.1f} ms,"
        f" median {sorted(took)[len(took) // 2]:.1f} ms"
        for call, took in sorted(ms.items())
    ]
    lines.append(
        f"E-87 {ROUTE}, {waiting} waiting: {sum(kept.count for kept in statements)} statements, the longest"
        f" {longest.largest * 1000:.1f} ms ({longest.shape.text!r})"
    )
    for line in lines:
        print(line)  # `pytest -s` locally
        job_summary(line)  # the job summary of the GitHub Actions run, where a passing test's output is never shown
    over = [f"{call}: {one:.1f} ms" for call, took in sorted(ms.items()) for one in took if one > BOUND_MS]
    assert not over, ", ".join(over)
    assert longest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"
