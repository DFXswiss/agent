"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): a placement whose first order waits on an access that
refuses the session's model writes the task's event `model_unavailable` (`access._first_wait`: the read
`NEWEST_SWITCH`, the audit row `session.model_switched` and the notification of the task's owner) inside two requests,
and each of them answers within 100 ms, every statement as well (`tests/platform/hub/statement_budget.py`):

- `POST /v1/device/outbox` with a device's refusal of a main session for lack of capacity: the hub places the next
  attempt in the same transaction (`agent_hub.sessions.transitions` -> `agent_hub.sessions.retry.start`), on the volume
  of `test_review_child_timing.estate` (sessions of many owners, a long log of decisions, limits and observations), with
  long task histories and the model switches of many other tasks added to the audit;
- `POST /v1/me/telegram/test` in its branch that places the owner's ended hosted orchestrator again
  (`agent_hub.monitorops.orchestrator.place`), on the volume of `test_notices_timing._seed`.

Each measured request writes the whole branch: a task of its own for the refusal, and for the test message a
different newest switch of the orchestrator's task before each call (outside the measure), so the read never
short-cuts. The test hub binds the access settings (`bound`), as production does: without them no access decision
runs in a placement at all. Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import gc
import logging
import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.features import AGENT_CODEX, CAPACITY_MOVE, MODEL_ACCESS_ORDER, PROGRAM_RECORDS, TASK_MODEL
from agent_hub.http import timing
from agent_hub.models import limits, moves
from agent_hub.notifications import signals as notifications
from agent_hub.scheduler import settings
from agent_hub.sessions import prompts
from agent_hub.sessions.taskstate import lock_task
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models import programs as kinds
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _limit, _settings
from tests.platform.hub.models.test_program_limits import DEFAULT
from tests.platform.hub.models.test_review_child_timing import ROOM, estate
from tests.platform.hub.monitor.test_monitor import _now
from tests.platform.hub.monitorops.test_notices_timing import SEEDED, _seed
from tests.platform.hub.quiet import quiet

__all__ = ["estate"]

pytestmark = pytest.mark.timing

BOUND_MS = 100.0
"""ADR-1191 section 1: every call within 100 ms, each single one."""
TRIES = 10
"""Measured requests of each route."""
HISTORY = 20_000
"""Audit rows of other actions per measured task of the refusal (production's long task histories; outside the partial
index `audit_task_rare` the read `NEWEST_SWITCH` uses, so they count by the table's size, whichever task they name)."""
SWITCHES = 200_000
"""Model switches of other tasks (`session.model_switched`, the rows of `audit_task_rare`)."""
HUB_LINE = re.compile(
    r"hub\.request method=(\w+) route=(\S+) kind=\w+ status=(\d+) ms=([0-9.]+) budget=\w+ statements=(\d+)"
    r" db_ms=([0-9.]+)"
)
"""The hub's line of one request (`agent_hub.http.timing.RequestClock`)."""
CODEX = {"agent_program": "codex-app-server", "provider_family": "openai", "access_kind": "subscription"}
MEASURED = "monitor"
"""The first transition reason the reset gives an orchestrator session a measured request placed, as
`test_notices_restarts_timing.MEASURED`: the cap of the orchestrator's placements does not count it."""

_AUDIT = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, target_kind, target_id, detail, prev_hash,
  hash)
SELECT s.base + k, date_trunc('milliseconds', %(now)s - make_interval(secs => %(n)s - k)), 'hub',
  CASE WHEN %(switches)s THEN 'session.model_switched'
    ELSE (ARRAY['event.append', 'session.transition', 'task.fields', 'pr.outcome'])[1 + k %% 4] END,
  'ok', %(org)s::uuid, CASE WHEN %(switches)s THEN md5(%(task)s || k)::uuid ELSE %(task)s::uuid END, 'task',
  %(task)s,
  CASE WHEN %(switches)s THEN jsonb_build_object('from_access', 'subscription', 'to_access', 'subscription',
    'from_model', 'm', 'to_model', 'm', 'cause', 'model_unavailable', 'until', NULL) ELSE '{}'::jsonb END,
  md5(%(task)s || 'p' || k || s.base) || md5(%(task)s || 'q' || k || s.base),
  md5(%(task)s || 'h' || k || s.base) || md5(%(task)s || 'j' || k || s.base)
FROM (SELECT max(seq) AS base FROM hub.audit) s, generate_series(1, %(n)s) k
"""
"""`n` audit rows before the hub's next one, oldest first: of other actions of `task`, or (`switches`) model switches of
as many other tasks. The chain's hashes are stand-ins: no check of the chain runs in this test."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The hub's settings bound, and the work a call leaves for after its answer on the real notification worker."""
    settings.bind(keys.hub.config)
    with real_decisions(keys.hub):
        yield
    settings.unbind()


def _history(owner: psycopg.Connection[Any], keys: Keys, task: str, n: int, *, switches: bool = False) -> None:
    owner.execute(_AUDIT, {"now": keys.hub.clock(), "n": n, "org": keys.org, "task": task, "switches": switches})


def _at_hub(caplog: pytest.LogCaptureFixture, route: str) -> list[tuple[float, int, float]]:
    """Every answered request of `route` (`POST /v1/...`) as the hub timed it: `(ms, statements, db ms)`."""
    found = []
    for record in caplog.records:
        line = HUB_LINE.search(record.getMessage())
        if line is not None and f"{line.group(1)} {line.group(2)}" == route and line.group(3).startswith("2"):
            found.append((float(line.group(4)), int(line.group(5)), float(line.group(6))))
    return found


def _statements(statements: timing.Timings, route: str) -> list[float]:
    """The largest duration in ms of each statement shape the requests of `route` ran."""
    path = route.partition(" ")[2]
    return [item.largest * 1000 for item in statements.snapshot().statements if path in item.owner]


def _measured(caplog: pytest.LogCaptureFixture, route: str, cold: timing.Timings, warm: timing.Timings) -> None:
    """Prints the figures of the `TRIES` requests of `route` (the first one's statements in `cold`, the others' in
    `warm`) and holds each request and each statement shape to the bound."""
    hub = _at_hub(caplog, route)
    largest = _statements(cold, route) + _statements(warm, route)
    print(f"\nE-87 hub {route}, the placement waits on a refused model (ms, statements, db ms) {hub}")
    print(f"\nE-87 its slowest statement shape: {max(largest, default=0.0):.1f} ms")
    first = sorted(cold.snapshot().statements, key=lambda item: -item.seconds)[:8]
    shapes = "; ".join(f"{item.seconds * 1000:.1f} ms x{item.count} {item.shape.text[:90]}" for item in first)
    print(f"\nE-87 the first request's costliest statement shapes: {shapes}")
    assert len(hub) == TRIES
    assert all(call[0] < BOUND_MS for call in hub), hub
    assert largest
    assert all(value < BOUND_MS for value in largest), largest


def _reset(keys: Keys, owner: psycopg.Connection[Any], task: str, now: datetime) -> None:
    """Sets the orchestrator's scene back outside the measure: the open test message delivered, the placed session
    stopped with the first transition reason `MEASURED`, and a newest switch of another cause, so the next placement's
    read finds no `model_unavailable` there."""
    keys.execute(
        "UPDATE hub.monitor_message SET outcome = 'delivered', outcome_at = now(), outcome_by = %s"
        " WHERE event = 'test' AND outcome IS NULL",
        keys.device.id,
    )
    ended = keys.rows(
        "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE task_id = %s AND depth = 0"
        " AND state NOT IN ('stopped', 'failed') RETURNING id::text, device_id",
        now,
        task,
    )
    model = kinds.FIRST.model
    detail = {
        "from_access": "subscription",
        "to_access": "subscription",
        "from_model": model,
        "to_model": model,
        "cause": moves.RENEWED,
        "until": None,
    }
    for session_id, device in ended:
        owner.execute(
            "UPDATE hub.session_transition SET reason = %s WHERE session_id = %s AND seq = 1", (MEASURED, session_id)
        )
        with transaction(keys.hub.pool) as connection:
            row = lock_task(connection, UUID(task))
            assert row is not None
            moves._row(connection, row, moves.Session(UUID(session_id), device, model, model), detail, now)


def _why(keys: Keys, caplog: pytest.LogCaptureFixture) -> str:
    """What the scheduler saw of the scene devices when an attempt stayed unplaced: their live sessions, presence,
    capacity, newest refusal, and the hub's last log lines other than the request lines."""
    devices = [keys.device.id, keys.issuer.id]
    live = keys.rows(
        "SELECT device_id::text, state, count(*) FROM hub.session WHERE device_id = ANY(%s::uuid[])"
        " AND state NOT IN ('stopped', 'failed') GROUP BY 1, 2",
        devices,
    )
    seen = keys.rows(
        "SELECT p.device_id::text, p.connected_at, p.last_heartbeat_at, d.capacity, d.features,"
        " (SELECT max(r.ended_at) FROM hub.session r WHERE r.device_id = d.id"
        " AND r.state_reason = 'capacity_exhausted') FROM hub.device_presence p JOIN hub.device d ON d.id = p.device_id WHERE p.device_id = ANY(%s::uuid[])",
        devices,
    )
    lines = [r.getMessage()[:200] for r in caplog.records if r.name != timing.LOGGER][-12:]
    return f"live={live} presence={seen} clock={keys.hub.clock()} log={lines}"


def _unavailable(keys: Keys, session: str) -> int:
    [(count,)] = keys.rows(
        "SELECT count(*) FROM hub.audit WHERE action = %s AND session_id = %s AND detail->>'cause' = %s",
        moves.ACTION,
        session,
        moves.MODEL_UNAVAILABLE,
    )
    return int(count)


def _devices(keys: Keys) -> None:
    """Both scene devices run the second program, carry the access orders out and are online with room; the refusing
    one is not counted free until its next heartbeat, so the attempt goes to the other one
    (`agent_hub.sessions.retry`)."""
    features = [MODEL_ACCESS_ORDER, AGENT_CODEX, CAPACITY_MOVE, PROGRAM_RECORDS]
    for device in (keys.device, keys.issuer):
        keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", features, device.id)
    _heartbeats(keys)


def _heartbeats(keys: Keys) -> None:
    """A heartbeat of both scene devices, with room: a device that refused a session counts as free again after it
    (`agent_hub.scheduler.load`)."""
    desk = keys.bill.meter.desk
    for device in (keys.device, keys.issuer):
        desk.online(device, ROOM)
        desk.set_capacity(device, ROOM)


@pytest.mark.usefixtures("estate")
def test_the_refusal_whose_attempt_waits_on_a_refused_model_answers_within_100_ms(
    keys: Keys,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`POST /v1/device/outbox`: a device refuses a main session of the second program on the owner's own subscription
    for lack of capacity, while that subscription refuses the session's model (a `refused_model` limit the session's
    own decision did not read). The attempt is placed in the request and waits on the refused subscription as its
    first order, so the request writes the task's event `model_unavailable` (`access._first_wait`)."""
    caplog.set_level(logging.INFO, logger="agent_hub")
    desk = keys.bill.meter.desk
    writer = keys.bill.scene.writer.id
    key = limits.own_key(writer, "openai")
    _devices(keys)
    _history(owner, keys, keys.org, SWITCHES, switches=True)
    _history(owner, keys, keys.org, TRIES * HISTORY)
    owner.execute("ANALYZE hub.audit")
    quiet(migrated_db, "hub.audit")
    by_id = {keys.device.id: keys.device, keys.issuer.id: keys.issuer}
    cold, statements = timing.Timings(), timing.Timings()
    gc.collect()  # the garbage of the seeding, as `test_autofix_timing` collects it before its loop
    caplog.clear()
    attempts: list[tuple[str, str | None, str, str, bool, int]] = []
    for number in range(TRIES):
        # one task at a time: its sessions end after its request, so no device fills up with waiting sessions
        task, session = (str(value) for value in desk.started(program=CODEX))
        monkeypatch.setattr(timing, "TIMINGS", cold if number == 0 else statements)
        [(device,)] = keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session)
        reporter = by_id[device]
        now = keys.hub.clock()
        # the refusal holds for the session's model; the session's own order was decided before it
        refused = {"at": now - timedelta(seconds=1), "until": now + timedelta(hours=6), "model": DEFAULT}
        _limit(keys, key, "refused_model", session, device_id=device, **refused)
        desk.walk(session, "vm_assigning", device=reporter)
        body = {
            "session_id": session,
            "state": "failed",
            "reason": "capacity_exhausted",
            "at": format_time(keys.hub.clock() - timedelta(seconds=0.04)),
        }
        with contracts_after():
            assert keys.status("session_transition", body, reporter) == ("ok", None)
        notifications.wait()
        [(attempt, placed, state)] = keys.rows(
            "SELECT id::text, device_id::text, state FROM hub.session WHERE task_id = %s AND depth = 0 AND id <> %s",
            task,
            session,
        )
        waits = placed is not None and _current(keys, attempt)[4] is not None
        seen = state if placed is not None else f"{state} {_why(keys, caplog)}"
        attempts.append((attempt, placed, device, seen, waits, _unavailable(keys, attempt)))
        # the next task's session is placed while no refusal holds: its own placement writes nothing; the task's
        # sessions end and both devices report again, so each is free for the next attempt (`agent_hub.scheduler.load`)
        keys.execute("UPDATE hub.access_limit SET ended_at = at WHERE access_key = %s AND ended_at IS NULL", key)
        keys.execute(
            "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE task_id = %s"
            " AND state NOT IN ('stopped', 'failed')",
            now,
            task,
        )
        _heartbeats(keys)
    for attempt, placed, refuser, state, waits, rows in attempts:
        assert placed is not None, (attempt, state)
        assert placed != refuser, attempt
        assert waits, attempt  # it waits for the end of the refusal
        assert rows == 1, attempt  # the whole branch ran in the request
    _measured(caplog, "POST /v1/device/outbox", cold, statements)


def test_the_test_message_whose_orchestrator_waits_on_a_refused_model_answers_within_100_ms(
    keys: Keys,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`POST /v1/me/telegram/test` places the owner's ended hosted orchestrator again (as
    `test_notices_restarts_timing`), and the new session's first order waits on the owner's own subscription, which
    refuses the model a person chose for the orchestrator's task: the request writes the task's event
    `model_unavailable` (`access._first_wait`). Before each call the reset sets the scene back outside the measure (the
    open test message delivered, the placed session stopped with the first transition reason `MEASURED`) and appends a
    newest switch of another cause, so every measured call writes the whole branch."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    ops = keys.bill.meter.ops
    writer = keys.bill.scene.writer.id
    session, _listed = _seed(ops, owner, monkeypatch, messages=True)
    now = _now(ops)
    [(task,)] = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    kinds.FIRST.own(keys)
    _settings(keys, "subscription")
    keys.execute("UPDATE hub.task SET model_id = %s, model_by_role = false WHERE id = %s", kinds.FIRST.model, task)
    keys.execute(
        "UPDATE hub.device SET features = features || ARRAY(SELECT f FROM unnest(%s::text[]) f"
        " WHERE NOT f = ANY(features))",
        [MODEL_ACCESS_ORDER, TASK_MODEL],
    )
    keys.execute("UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE id = %s", now, session)
    with transaction(keys.hub.pool) as connection:
        prompts.record_starts(connection, [task], now)
    owner.execute("ANALYZE hub.prompt_route_start")
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, "prompt_route_start")))
    browser = keys.bill.scene.writer.browser
    key = limits.own_key(writer)
    placed: list[str] = []

    def call() -> str:
        response = browser.post("/v1/me/telegram/test", json={})
        assert response.status_code == 200, response.text
        assert response.json()["ordered"] is True
        [(new,)] = keys.rows(
            "SELECT id::text FROM hub.session WHERE task_id = %s AND depth = 0 AND state NOT IN ('stopped', 'failed')",
            task,
        )
        return str(new)

    owner.execute("ALTER TABLE hub.session_transition DISABLE TRIGGER session_transition_no_change")
    try:
        # the first placement shows the access the orchestrator's session gets; the refusal of its model follows
        first = call()
        current = _current(keys, first)
        assert current[1:3] == ("subscription", "own"), current
        refused = {"at": now - timedelta(seconds=1), "until": now + timedelta(hours=6), "model": kinds.FIRST.model}
        _limit(keys, key, "refused_model", first, **refused)
        notifications.wait()
        cold, statements = timing.Timings(), timing.Timings()
        gc.collect()  # the garbage of the seeding, as `test_autofix_timing` collects it before its loop
        caplog.clear()
        for number in range(TRIES):
            _reset(keys, owner, task, now)
            monkeypatch.setattr(timing, "TIMINGS", cold if number == 0 else statements)
            placed.append(call())
            notifications.wait()
        _reset(keys, owner, task, now)
    finally:
        owner.execute("ALTER TABLE hub.session_transition ENABLE ALWAYS TRIGGER session_transition_no_change")
    for session_id in placed:
        assert _current(keys, session_id)[4] is not None  # it waits for the end of the refusal
        assert _unavailable(keys, session_id) == 1  # the whole branch ran in the request
    _measured(caplog, "POST /v1/me/telegram/test", cold, statements)
