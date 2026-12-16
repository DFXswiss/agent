"""U-HUB-sessions: the starts of the prompt routing (`agent_hub.sessions.prompts`, module docstring "Starts"; ADR-1191,
KONZEPT E-87).

`routing_of` routes asked main sessions from the newest start before them on, `GET /v1/device/state` and the device's
checks read it instead of `routing` over every prompt of the tasks. These tests generate histories of tasks with
random main sessions, prompts, steps, refusals, withdrawals, carry-overs, attempts that take over and redeliveries,
spread around the time the steps began to be matched by time (`hub.prompt_steps_by_time`), and hold that:

- every main session is routed by `routing_of` exactly as by `routing`, after the starts of the history were stored
  (`record_starts`, as the job `prompts.route_starts` stores them) and after the migration's backfill alone;
- a stored start stays right: after late events that can still reach an ended session (a refusal, a confirmed
  withdrawal) and after new prompts, steps, ends and main sessions, without storing the starts again;
- the hub stores the starts in its own flows: the next main session after an end that hands nothing on is a start, a
  carry-over and an attempt that takes over are none.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.sessions import jobs, prompts
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.tasks.support import Desk

ORG, WG, OWNER = (UUID(f"0195c000-0000-7000-8000-00000000000{n}") for n in range(1, 4))
TASKS = 40
SEEDS = range(8)
MIGRATION = "20261215234412_prompt_route_start"


@dataclass
class History:
    """The generated rows of the tasks, written with `write`."""

    tasks: list[UUID] = field(default_factory=list)
    sessions: list[dict[str, Any]] = field(default_factory=list)
    transitions: list[tuple[UUID, int, str, str | None, datetime]] = field(default_factory=list)
    events: list[tuple[UUID, UUID, datetime]] = field(default_factory=list)
    refusals: list[tuple[UUID, UUID, datetime]] = field(default_factory=list)
    withdrawals: list[tuple[UUID, UUID, datetime, datetime | None]] = field(default_factory=list)
    latest: datetime | None = None
    """The latest time of the generated rows: the late events come after it."""


def _since(connection: psycopg.Connection[Any]) -> datetime:
    row = connection.execute("SELECT since FROM hub.prompt_steps_by_time").fetchone()
    assert row is not None
    return row[0]  # type: ignore[no-any-return]


def _task(rng: random.Random, history: History, since: datetime) -> None:
    """One task: 1-7 main sessions, each with prompts received in its window, steps (some of them uncounted turns),
    a refusal now and then, an end (the last one may still run), a first transition that may take over, a redelivery
    now and then; some prompts withdrawn or only asked to be withdrawn."""
    task = uuid4()
    history.tasks.append(task)
    at = since - timedelta(days=2) + timedelta(minutes=rng.randint(0, 3000))
    count = rng.randint(1, 7)
    created = []
    for _number in range(count):
        at += timedelta(minutes=rng.randint(1, 900))
        created.append(at)
    ids = [uuid4() for _ in range(count)]
    task_prompts: list[UUID] = []
    for index, session in enumerate(ids):
        start = created[index]
        end = created[index + 1] if index + 1 < count else start + timedelta(minutes=rng.randint(1, 900))
        span = max(1, int((end - start).total_seconds()))
        received = sorted(start + timedelta(seconds=rng.randint(0, span - 1)) for _ in range(rng.randint(0, 6)))
        if index > 0 and rng.random() < 0.3:
            received.insert(0, start)  # the prompt that created the session: received at its creation
        for moment in received:
            event = uuid4()
            history.events.append((task, event, moment))
            task_prompts.append(event)
        last = index + 1 == count
        state = rng.choice(["idle", "working", "stopping", "stopped", "failed"] if last else ["stopped", "failed"])
        state = state if last or rng.random() < 0.9 else "stopping"
        reason = rng.choice([None, None, None, None, *prompts.RETRY_REASONS[:4]]) if index > 0 else None
        history.transitions.append((session, 1, "requested", reason, start))
        seq = 1
        for _step in range(rng.randint(0, len(received) + 2)):
            seq += 1
            moment = start + timedelta(seconds=rng.randint(0, span + 120))
            turn = rng.choice([None, None, None, None, None, prompts.PLATFORM_TURN, prompts.TYPED_TURN])
            history.transitions.append((session, seq, "working", turn, moment))
        if rng.random() < 0.25:
            history.refusals.append((task, session, start + timedelta(seconds=rng.randint(0, span))))
        redeliver = rng.choice(task_prompts) if task_prompts and rng.random() < 0.2 else None
        history.sessions.append({"id": session, "task": task, "created": start, "state": state, "redeliver": redeliver})
        latest = end + timedelta(seconds=180)
        history.latest = latest if history.latest is None else max(history.latest, latest)
    for event in task_prompts:
        draw = rng.random()
        if draw < 0.06:
            history.withdrawals.append((task, event, since - timedelta(days=3), since))
        elif draw < 0.1:
            history.withdrawals.append((task, event, since - timedelta(days=3), None))


def write(admin: psycopg.Connection[Any], history: History, number: int) -> None:
    """The rows as the hub stores them (replica role: no parents, no history triggers)."""
    admin.execute("SET session_replication_role = replica")
    for offset, task in enumerate(history.tasks):
        admin.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
            " status_at, rank) VALUES (%s, %s, %s, %s, 'working', now(), now(), now(), %s, now(), hub.rank_head(%s))",
            (task, ORG, WG, OWNER, number + offset, number + offset),
        )
    for row in history.sessions:
        admin.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at,"
            " redeliver_event_id) VALUES (%s, %s, %s, %s, %s, 0, %s, %s, %s)",
            (row["id"], row["task"], ORG, WG, OWNER, row["state"], row["created"], row["redeliver"]),
        )
    for session, seq, state, reason, moment in history.transitions:
        admin.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (session, seq, state, reason, moment, moment),
        )
    top = admin.execute("SELECT COALESCE(max(scope_seq), 0) FROM hub.event WHERE scope_id = %s", (WG,)).fetchone()
    assert top is not None
    for seq, (task, event, moment) in enumerate(sorted(history.events, key=lambda row: row[2]), start=top[0] + 1):
        admin.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind,"
            " kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at) VALUES (%s, %s, %s, 'wg', %s, %s,"
            " %s, %s, 'user', 'prompt', 'r', 1, %s, 0, '', '', %s, 0, %s)",
            (WG, seq, event, ORG, WG, task, OWNER, moment, bytes(64), moment),
        )
    for task, session, moment in history.refusals:
        _refusal(admin, task, session, moment)
    for task, event, requested, withdrawn in history.withdrawals:
        admin.execute(
            "INSERT INTO hub.prompt_withdrawal (event_id, task_id, requested_by, requested_at, withdrawn_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            (event, task, OWNER, requested, withdrawn),
        )
    history.transitions.clear()
    history.events.clear()
    history.refusals.clear()
    history.withdrawals.clear()


def _refusal(admin: psycopg.Connection[Any], task: UUID, session: UUID, moment: datetime) -> None:
    top = admin.execute("SELECT COALESCE(max(seq), 0) + 1 FROM hub.audit").fetchone()
    assert top is not None
    seq = int(top[0])
    admin.execute(
        "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, session_id, detail, prev_hash,"
        " hash) VALUES (%s, date_trunc('milliseconds', %s::timestamptz), 'device', 'session.prompt_refused', 'ok',"
        " %s, %s, %s, '{}', CASE WHEN %s > 1 THEN md5((%s - 1)::text) || md5((-(%s - 1))::text) END,"
        " md5(%s::text) || md5((-%s)::text))",
        (seq, moment, ORG, task, session, seq, seq, seq, seq, seq),
    )


def _mains(connection: psycopg.Connection[Any], tasks: list[UUID]) -> list[str]:
    rows = connection.execute(
        "SELECT id FROM hub.session WHERE task_id = ANY(%s) AND depth = 0 ORDER BY id", (tasks,)
    ).fetchall()
    return [str(row[0]) for row in rows]


def _same(connection: psycopg.Connection[Any], tasks: list[UUID]) -> int:
    """Every main session routed alike by `routing_of` (asked alone, and all live ones of a task together) and by
    `routing`; the number of main sessions compared."""
    full = prompts.routing(connection, tasks)
    sessions = _mains(connection, tasks)
    for session in sessions:
        assert prompts.routing_of(connection, [session])[session] == full[session], session
    live = connection.execute(
        "SELECT id FROM hub.session WHERE task_id = ANY(%s) AND depth = 0 AND state NOT IN ('stopped', 'failed')",
        (tasks,),
    ).fetchall()
    together = prompts.routing_of(connection, [row[0] for row in live])
    for row in live:
        assert together[str(row[0])] == full[str(row[0])]
    return len(sessions)


def _starts(connection: psycopg.Connection[Any]) -> set[str]:
    return {str(row[0]) for row in connection.execute("SELECT session_id FROM hub.prompt_route_start").fetchall()}


def _late(rng: random.Random, admin: psycopg.Connection[Any], history: History, now: datetime) -> list[UUID]:
    """What can still reach the tasks after their starts were stored: refusals of ended sessions, confirmed and new
    withdrawals, prompts and steps of the newest sessions, and for some tasks the end of the newest session and a new
    main session after it (with the redelivery set before it, as the hub sets it). The tasks that got a new session."""
    admin.execute("SET session_replication_role = replica")
    renewed: list[UUID] = []
    for task in history.tasks:
        sessions = [row for row in history.sessions if row["task"] == task]
        for row in sessions:
            if row["state"] in ("stopped", "failed") and rng.random() < 0.3:
                _refusal(admin, task, row["id"], now)
        events = [row[0] for row in admin.execute("SELECT id FROM hub.event WHERE task_id = %s", (task,)).fetchall()]
        for event in events:
            if rng.random() < 0.08:
                admin.execute(
                    "INSERT INTO hub.prompt_withdrawal (event_id, task_id, requested_by, requested_at, withdrawn_at)"
                    " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (event_id) DO UPDATE SET withdrawn_at ="
                    " COALESCE(hub.prompt_withdrawal.withdrawn_at, EXCLUDED.withdrawn_at)",
                    (event, task, OWNER, now - timedelta(days=5), now),
                )
        newest = sessions[-1]
        later = now + timedelta(minutes=rng.randint(1, 50))
        for _ in range(rng.randint(0, 3)):
            history.events.append((task, uuid4(), later))
            later += timedelta(seconds=rng.randint(1, 30))
        if newest["state"] not in ("stopped", "failed"):
            top = admin.execute(
                "SELECT max(seq) FROM hub.session_transition WHERE session_id = %s", (newest["id"],)
            ).fetchone()
            assert top is not None
            for step in range(rng.randint(0, 3)):
                history.transitions.append((newest["id"], top[0] + 1 + step, "working", None, later))
                later += timedelta(seconds=rng.randint(1, 30))
        if rng.random() < 0.5:
            end = rng.choice(["stopped", "failed", "stopping"])
            redeliver = rng.choice(events) if events and rng.random() < 0.2 else newest["redeliver"]
            admin.execute(
                "UPDATE hub.session SET state = %s, redeliver_event_id = %s WHERE id = %s",
                (end, redeliver, newest["id"]),
            )
            newest["state"] = end
            created = later + timedelta(seconds=1)
            following = uuid4()
            reason = rng.choice([None, None, *prompts.RETRY_REASONS[:3]])
            history.sessions.append(
                {"id": following, "task": task, "created": created, "state": "idle", "redeliver": None}
            )
            admin.execute(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
                " VALUES (%s, %s, %s, %s, %s, 0, 'idle', %s)",
                (following, task, ORG, WG, OWNER, created),
            )
            history.transitions.append((following, 1, "requested", reason, created))
            renewed.append(task)
    write(admin, History(tasks=[], transitions=history.transitions, events=history.events), 0)
    return renewed


@pytest.fixture
def histories(migrated_db: HubDatabase, request: pytest.FixtureRequest) -> tuple[random.Random, History]:
    rng = random.Random(request.param)
    with migrated_db.admin() as admin:
        since = _since(admin)
        history = History()
        for _ in range(TASKS):
            _task(rng, history, since)
        write(admin, history, 500_000)
    return rng, history


@pytest.mark.parametrize("histories", SEEDS, indirect=True)
def test_the_routing_from_the_starts_routes_like_the_full_routing(
    migrated_db: HubDatabase, histories: tuple[random.Random, History]
) -> None:
    rng, history = histories
    assert history.latest is not None
    now = history.latest + timedelta(hours=1)
    with migrated_db.connect(migrated_db.writer_role) as writer:
        # without a start: the same, every main session read from the task's first one
        assert _same(writer, history.tasks) == len(history.sessions)
        stored = prompts.record_starts(writer, history.tasks, now)
        writer.commit()
        assert stored == len(_starts(writer))
        assert _same(writer, history.tasks) == len(history.sessions)
        # a second pass finds nothing new
        assert prompts.record_starts(writer, history.tasks, now) == 0
        before = _starts(writer)
    with migrated_db.admin() as admin:
        renewed = _late(rng, admin, history, now)
    with migrated_db.connect(migrated_db.writer_role) as writer:
        # the stored starts hold after the late events, before the new sessions' starts are stored
        assert _starts(writer) == before
        assert _same(writer, history.tasks) == len(history.sessions)
        # the hook of the new sessions (`lifecycle.create_main_session`) stores theirs; still the same routing
        prompts.record_starts(writer, renewed, now + timedelta(days=1))
        writer.commit()
        assert _starts(writer) >= before
        assert _same(writer, history.tasks) == len(history.sessions)


@pytest.mark.parametrize("histories", SEEDS[:2], indirect=True)
def test_the_job_stores_the_starts_of_the_tasks_with_a_live_session(
    migrated_db: HubDatabase,
    histories: tuple[random.Random, History],
    hub_pool: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`prompts.route_starts` walks the tasks with a main session that has not ended in passes of `BATCH`, from its
    cursor on and around again: after one round every start of these tasks is stored, the other tasks get none, and a
    second round stores nothing."""
    _rng, history = histories
    assert history.latest is not None
    now = history.latest + timedelta(hours=1)
    monkeypatch.setattr(jobs, "BATCH", 7)
    monkeypatch.setattr(jobs._Cursor, "last", jobs._FIRST)
    context = SimpleNamespace(pool=hub_pool, clock=lambda: now)
    live = sorted({row["task"] for row in history.sessions if row["state"] not in ("stopped", "failed")})
    rounds = len(live) // jobs.BATCH + 1
    stored = sum(jobs.route_starts_pass(context) for _ in range(rounds))
    assert jobs._Cursor.last == jobs._FIRST
    with migrated_db.connect(migrated_db.writer_role) as writer:
        assert stored == len(_starts(writer))
        assert prompts.record_starts(writer, live, now) == 0
        others = [task for task in history.tasks if task not in live]
        tasks = {str(row[0]) for row in writer.execute("SELECT DISTINCT task_id FROM hub.prompt_route_start")}
        assert tasks.isdisjoint(str(task) for task in others)
        writer.rollback()
    assert sum(jobs.route_starts_pass(context) for _ in range(rounds)) == 0


def _backfill() -> str:
    """The backfill statement of the migration (the starts after a failed session whose next one takes nothing over)."""
    text = Path(migrate.__file__).with_name("migrations").joinpath(f"{MIGRATION}.sql").read_text(encoding="utf-8")
    found = re.search(r"INSERT INTO hub\.prompt_route_start .*?ON CONFLICT DO NOTHING;", text, re.DOTALL)
    assert found is not None
    return found.group(0)


@pytest.mark.parametrize("histories", SEEDS[:4], indirect=True)
def test_the_backfill_of_the_migration_stores_only_true_starts(
    migrated_db: HubDatabase, histories: tuple[random.Random, History]
) -> None:
    _rng, history = histories
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute(_backfill())
    with migrated_db.connect(migrated_db.writer_role) as writer:
        backfilled = _starts(writer)
        assert backfilled, "the histories hold failed sessions without an attempt after them"
        assert _same(writer, history.tasks) == len(history.sessions)
        prompts.record_starts(writer, history.tasks, _since(writer))
        writer.commit()
        # the routing finds every start the backfill stored, and more
        assert _starts(writer) > backfilled


def test_the_backfill_names_the_reasons_of_the_attempts_that_take_over() -> None:
    reasons = re.findall(r"'([a-z_]+)'", _backfill().split("ARRAY[")[1].split("]")[0])
    assert reasons == list(prompts.RETRY_REASONS)


# --- the hub's own flows ----------------------------------------------------------------------------------------------


def _start_rows(desk: Desk, task: str) -> list[str]:
    return [str(row[0]) for row in desk.rows("SELECT session_id FROM hub.prompt_route_start WHERE task_id = %s", task)]


def test_the_hub_stores_a_start_after_an_end_that_hands_nothing_on(desk: Desk) -> None:
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle")
    desk.transition(first, "stopped")
    assert _start_rows(desk, task) == []  # no next session yet
    desk.hub.clock.advance(5)
    second = desk.prompt(desk.scene.writer, task).json()["session_id"]
    assert _start_rows(desk, task) == [second]
    # a session that fails for its own work (no attempt follows) hands nothing on either
    desk.walk(second, "vm_assigning", "prompt_delivering", "working", "idle")
    desk.transition(second, "failed", "oom")
    desk.hub.clock.advance(5)
    third = desk.prompt(desk.scene.writer, task).json()["session_id"]
    assert _start_rows(desk, task) == [second, third]
    with desk.hub.pool.connection() as connection:
        assert prompts.routing_of(connection, [third]) == {third: prompts.routing(connection, [task])[third]}


def test_a_carry_over_is_no_start(desk: Desk) -> None:
    """A session the device ends after it delivered a prompt while another one waits hands it to the next session,
    which the hub creates at once: that one is no start (the routing of the ended one decides what it gets)."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle")
    desk.prompt(desk.scene.writer, task)
    desk.hub.clock.advance(1)
    desk.transition(first, "stopped")
    following = desk.rows("SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 AND id <> %s", task, first)
    assert len(following) == 1
    assert _start_rows(desk, task) == []
    with desk.hub.pool.connection() as connection:
        session = str(following[0][0])
        assert prompts.routing_of(connection, [session])[session] == prompts.routing(connection, [task])[session]
        assert prompts.routing_of(connection, [session])[session].pending


def test_an_end_while_the_next_session_exists_stores_the_start(desk: Desk) -> None:
    """A follow-up while the session is `stopping` creates the next main session before the end: the end stores it
    (`record_starts_after_end`)."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "stopping")
    desk.hub.clock.advance(1)
    second = desk.prompt(desk.scene.writer, task).json()["session_id"]
    assert second != first
    assert _start_rows(desk, task) == []  # its predecessor still ends
    desk.hub.clock.advance(1)
    desk.transition(first, "stopped")
    assert _start_rows(desk, task) == [second]
