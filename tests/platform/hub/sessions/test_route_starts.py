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
from agent_hub.sessions.derive import RUNNER_NOT_UPDATED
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
        reason = rng.choice([None, None, None, None, *BACKFILL_REASONS[:4]]) if index > 0 else None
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
    withdrawals, prompts committed late with a receive time in an earlier session's window, main sessions committed
    late and ordered before newer ones, prompts and steps of the newest sessions, and for some tasks the end of the
    newest session and a new main session after it (with the redelivery set before it, as the hub sets it). The tasks
    that got a new session."""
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
        first, newest = sessions[0], sessions[-1]
        span = max(1, int((newest["created"] - first["created"]).total_seconds()))
        if rng.random() < 0.3:
            # a prompt whose transaction read its receive time long before and commits only now (a follow-up of
            # `POST /v1/events`, or one whose session came after its time was read): numbered after every stored one,
            # received in an earlier session's window
            history.events.append((task, uuid4(), first["created"] + timedelta(seconds=rng.randint(0, span))))
        if rng.random() < 0.15 and len(sessions) > 1:
            # a main session that commits only now, ordered before newer ones (its time read before theirs)
            moment = first["created"] + timedelta(seconds=rng.randint(1, span))
            late = uuid4()
            history.sessions.insert(
                history.sessions.index(first),
                {"id": late, "task": task, "created": moment, "state": "stopped", "redeliver": None},
            )
            admin.execute(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
                " VALUES (%s, %s, %s, %s, %s, 0, 'stopped', %s)",
                (late, task, ORG, WG, OWNER, moment),
            )
            history.transitions.append((late, 1, "requested", None, moment))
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
            reason = rng.choice([None, None, *BACKFILL_REASONS[:3]])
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
    rng, history = histories
    assert history.latest is not None
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute(_backfill())
    with migrated_db.connect(migrated_db.writer_role) as writer:
        backfilled = _starts(writer)
        assert backfilled, "the histories hold failed sessions without an attempt after them"
        assert _same(writer, history.tasks) == len(history.sessions)
        writer.rollback()
    with migrated_db.admin() as admin:
        # what an older hub still serving during the rollout, or any later writer, adds after the backfill
        _late(rng, admin, history, history.latest + timedelta(hours=1))
    with migrated_db.connect(migrated_db.writer_role) as writer:
        assert _same(writer, history.tasks) == len(history.sessions)
        assert prompts.record_starts(writer, history.tasks, _since(writer)) > 0
        writer.commit()
        assert _starts(writer) >= backfilled
        assert _same(writer, history.tasks) == len(history.sessions)


LATER_REASONS = (prompts.OPEN_PULL_REASON, prompts.REPAIR_REASON, RUNNER_NOT_UPDATED)
"""The reasons of `prompts.RETRY_REASONS` added after the backfill ran: no session of the history the backfill read
carries one (ADR-1517 and ADR-4983 came later, `runner_not_updated` with #1940 on 2026-12-22), and a migration on the
base branch never changes."""
BACKFILL_REASONS = tuple(reason for reason in prompts.RETRY_REASONS if reason not in LATER_REASONS)
"""The reasons the backfill knew, in their order: the generated histories draw from these, as the history the
backfill read held no other (`RETRY_REASONS[:4]` named them until #1940 put `runner_not_updated` among them)."""


def test_the_backfill_names_the_reasons_of_the_attempts_that_take_over() -> None:
    reasons = re.findall(r"'([a-z_]+)'", _backfill().split("ARRAY[")[1].split("]")[0])
    assert reasons == [reason for reason in prompts.RETRY_REASONS if reason not in LATER_REASONS]
    assert set(LATER_REASONS) <= set(prompts.RETRY_REASONS)


# --- what the read of the prompts reads -------------------------------------------------------------------------------

LONG_TASKS = 20
LONG_PROMPTS = 1000
"""Tasks and prompts per task of `test_the_prompts_since_a_start_are_read_from_it_on`."""


def _scans(node: dict[str, Any], relation: str) -> list[dict[str, Any]]:
    """The nodes of an `EXPLAIN (FORMAT JSON)` plan that read `hub.<relation>`."""
    found = [node] if node.get("Relation Name") == relation else []
    return found + [scan for child in node.get("Plans", []) for scan in _scans(child, relation)]


@pytest.mark.parametrize("mode", ["force_custom_plan", "force_generic_plan"])
def test_the_prompts_since_a_start_are_read_from_it_on(migrated_db: HubDatabase, mode: str) -> None:
    """`PROMPTS_SINCE_SQL` reads a task's prompts since its start and none before it: the time is a condition of the
    index `event_task_prompt_route`, in the plan for the values and in the generic one. As a filter of the join every
    prompt of the task was read, 23 index pages one after the other for 1,625 prompts, 247 ms on a slow disk (ADR-1191).
    Without a start (NULL) every prompt is read and returned."""
    with migrated_db.admin() as admin:
        at = _since(admin) + timedelta(days=1)
        tasks = [uuid4() for _ in range(LONG_TASKS)]
        write(admin, History(tasks=tasks), 900_000)
        admin.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind,"
            " kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at)"
            " SELECT %(wg)s, (n - 1) * %(tasks)s + k, gen_random_uuid(), 'wg', %(org)s, %(wg)s, task, %(owner)s,"
            " 'user', 'prompt', 'r', 1, received, 0, '', '', %(sig)s, 0, received"
            " FROM unnest(%(ids)s::uuid[]) WITH ORDINALITY AS t(task, k), generate_series(1, %(prompts)s) n,"
            " LATERAL (SELECT %(at)s::timestamptz + n * interval '1 minute') r(received) ORDER BY n, k",
            {
                "wg": WG,
                "org": ORG,
                "owner": OWNER,
                "sig": bytes(64),
                "ids": tasks,
                "tasks": LONG_TASKS,
                "prompts": LONG_PROMPTS,
                "at": at,
            },
        )
        admin.execute("VACUUM (ANALYZE) hub.event")
    late = at + timedelta(minutes=LONG_PROMPTS - 9)
    with migrated_db.connect(migrated_db.writer_role) as writer:
        writer.execute(f"SET plan_cache_mode = {mode}")
        types = iter(("$1", "$2"))
        statement = re.sub("%s", lambda _found: next(types), prompts.PROMPTS_SINCE_SQL)
        writer.execute(f"PREPARE prompts_since (uuid[], timestamptz[]) AS {statement}", prepare=False)
        for since, expected in ((late, 10), (None, LONG_PROMPTS)):
            # only `EXECUTE` of a prepared statement follows the mode, and it takes its values as literals
            execute = psycopg.ClientCursor(writer).mogrify(
                "EXPLAIN (ANALYZE, FORMAT JSON) EXECUTE prompts_since (%s::uuid[], %s::timestamptz[])",
                ([tasks[3]], [since]),
            )
            [(explained,)] = writer.execute(execute, prepare=False).fetchall()
            plan = explained[0]["Plan"]
            [scan] = _scans(plan, "event")
            assert scan["Index Name"] == "event_task_prompt_route", plan
            assert "received_at" in scan["Index Cond"], plan
            assert scan["Actual Rows"] * scan["Actual Loops"] == expected, plan
        found = prompts._prompts_since(writer, {str(tasks[3]): late, str(tasks[4]): None})
        assert [prompt.received_at for prompt in found[str(tasks[3])]] == [
            late + timedelta(minutes=minute) for minute in range(10)
        ]
        assert found[str(tasks[4])] == prompts.task_prompts(writer, [tasks[4]])[str(tasks[4])]
        assert len(found[str(tasks[4])]) == LONG_PROMPTS


# --- the hub's own flows ----------------------------------------------------------------------------------------------


def _start_rows(desk: Desk, task: str) -> list[str]:
    return [
        str(row[0])
        for row in desk.rows(
            "SELECT session_id FROM hub.prompt_route_start WHERE task_id = %s ORDER BY created_at, session_id", task
        )
    ]


def test_the_hub_stores_a_start_after_an_end_that_hands_nothing_on(desk: Desk) -> None:
    desk.offline(desk.scene.other_device)  # one device: every session of the task reports from it (ADR-1452)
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


# --- races: what commits after a start was recorded ------------------------------------------------------------------


@dataclass(frozen=True)
class Scene:
    """One task with main session `main` (created at `at`): prompt `first` delivered by a step, `later` pending."""

    task: UUID
    main: UUID
    at: datetime
    first: UUID
    later: UUID | None


def _scene(db: HubDatabase, *, pending: bool) -> Scene:
    with db.admin() as admin:
        at = _since(admin) + timedelta(days=1)
        task, main, first = uuid4(), uuid4(), uuid4()
        later = uuid4() if pending else None
        history = History(tasks=[task])
        history.sessions.append({"id": main, "task": task, "created": at, "state": "idle", "redeliver": None})
        history.transitions += [(main, 1, "requested", None, at), (main, 2, "working", None, at + timedelta(seconds=2))]
        history.events.append((task, first, at + timedelta(seconds=1)))
        if later is not None:
            history.events.append((task, later, at + timedelta(seconds=3)))
        write(admin, history, 700_000)
    return Scene(task, main, at, first, later)


def _prompt(connection: psycopg.Connection[Any], task: UUID, moment: datetime) -> UUID:
    """A prompt event of the task received at `moment`, numbered next in the workgroup's scope (in the caller's
    transaction: the next number is taken while the transaction is open, as the scope head is held)."""
    event = uuid4()
    connection.execute(
        "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind, kind,"
        " ref, epoch, ts, lh, header_text, ct, sig, size, received_at) SELECT %s, COALESCE(max(scope_seq), 0) + 1,"
        " %s, 'wg', %s, %s, %s, %s, 'user', 'prompt', 'r', 1, %s, 0, '', '', %s, 0, %s FROM hub.event"
        " WHERE scope_id = %s",
        (WG, event, ORG, WG, task, OWNER, moment, bytes(64), moment, WG),
    )
    return event


def _successor(
    connection: psycopg.Connection[Any], scene: Scene, created: datetime, reason: str | None, ended: str = "failed"
) -> UUID:
    """What a path that holds only the task lock does (a device failure's successor, `failover.successor`): the main
    session ends (`failed`, or `ended`) and the next one is created with the first transition's `reason`."""
    following = uuid4()
    connection.execute("UPDATE hub.session SET state = %s, ended_at = %s WHERE id = %s", (ended, created, scene.main))
    connection.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, 0, 'requested', %s)",
        (following, scene.task, ORG, WG, OWNER, created),
    )
    connection.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
        " VALUES (%s, 1, 'requested', %s, %s, %s)",
        (following, reason, created, created),
    )
    return following


def _routed_alike(db: HubDatabase, scene: Scene, session: UUID) -> prompts.Routed:
    with db.connect(db.writer_role) as writer:
        full = prompts.routing(writer, [scene.task])[str(session)]
        # the reader of the device state, `device_pending`, `device_holder` and `carry_over`
        assert prompts.routing_of(writer, [session])[str(session)] == full
        return full


@pytest.mark.parametrize("locked", [True, False], ids=["follow-up", "events-route"])
def test_a_prompt_committed_after_the_start_was_recorded_is_routed(migrated_db: HubDatabase, locked: bool) -> None:
    """The order of the review of #1341: a follow-up stores its prompt at t_p and waits for the task lock; meanwhile a
    path that holds only the task lock ends the main session and creates the successor of a device failure at t_p + 20
    ms, which takes over what the ended session did not deliver; the follow-up commits after it. The prompt lies in
    the ended session's window and goes to the successor. With the follow-up's prompt lock held (`add_prompt`) no start
    is recorded; a prompt of `POST /v1/events`, which takes no lock of the task, lets a start be recorded, and the
    reader does not use it (`prompts.STILL_A_START`, check 1). Either way the successor gets the prompt."""
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415

    scene = _scene(migrated_db, pending=False)
    t_p = scene.at + timedelta(minutes=5)
    with migrated_db.admin(autocommit=False) as follow_up, migrated_db.connect(migrated_db.writer_role) as hub:
        if locked:
            follow_up.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(scene.task)))
        prompt = _prompt(follow_up, scene.task, t_p)
        successor = _successor(hub, scene, t_p + timedelta(milliseconds=20), "device_failed")
        assert prompts.record_starts(hub, [scene.task], t_p) == (0 if locked else 1)
        hub.commit()
        follow_up.commit()
    routed = _routed_alike(migrated_db, scene, successor)
    assert [item.event_id for item in routed.pending] == [str(prompt)]
    with migrated_db.connect(migrated_db.writer_role) as writer:
        # the ended session hands the prompt on, so the successor is no start; nothing new is stored
        assert prompts.record_starts(writer, [scene.task], t_p) == 0


def test_the_mark_is_of_the_task_s_own_workgroup(migrated_db: HubDatabase) -> None:
    """Review 2 of #1341: `scope_seq` is counted per scope, and a prompt event of another workgroup's scope naming the
    task (stored before #668; the routing reads only the task's own workgroup's prompts) must not lift the mark into
    that numbering. With such an event at number 1,000,000 the start is recorded; a prompt of the own workgroup received
    before the start commits afterwards with number 2: the reader does not use the start, and the next session gets
    the prompt as `routing` routes it."""
    scene = _scene(migrated_db, pending=False)
    other = uuid4()
    with migrated_db.admin() as admin:
        admin.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind,"
            " kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at) VALUES (%s, 1000000, %s, 'wg', %s,"
            " %s, %s, %s, 'user', 'prompt', 'r', 1, %s, 0, '', '', %s, 0, %s)",
            (other, uuid4(), ORG, other, scene.task, OWNER, scene.at, bytes(64), scene.at + timedelta(seconds=5)),
        )
    created = scene.at + timedelta(minutes=5)
    with migrated_db.connect(migrated_db.writer_role) as hub:
        start = _successor(hub, scene, created, None, ended="stopped")
        assert prompts.record_starts(hub, [scene.task], created) == 1
        hub.commit()
        marks = hub.execute("SELECT seq_mark FROM hub.prompt_route_start WHERE session_id = %s", (start,)).fetchall()
    assert marks == [(1,)]  # the number of the own workgroup's delivered prompt, not 1,000,000
    with migrated_db.admin() as late:
        prompt = _prompt(late, scene.task, created - timedelta(seconds=30))
    routed = _routed_alike(migrated_db, scene, start)
    assert [item.event_id for item in routed.pending] == [str(prompt)]


def test_a_main_session_committed_after_the_start_was_recorded_is_routed(migrated_db: HubDatabase) -> None:
    """A start after a failed session whose successor takes nothing over; then a main session ordered between them
    commits (its time was read before): an attempt that takes over the failed session's pending prompt and, ended
    `stopped`, hands it to the start. The reader does not use the start any more (`prompts.STILL_A_START`, check 2)."""
    scene = _scene(migrated_db, pending=True)
    assert scene.later is not None
    created = scene.at + timedelta(minutes=5)
    with migrated_db.connect(migrated_db.writer_role) as hub:
        start = _successor(hub, scene, created, None)
        assert prompts.record_starts(hub, [scene.task], created) == 1
        hub.commit()
    assert _routed_alike(migrated_db, scene, start).pending == ()
    with migrated_db.admin() as late:
        between = uuid4()
        moment = created - timedelta(minutes=1)
        late.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, 0, 'stopped', %s)",
            (between, scene.task, ORG, WG, OWNER, moment),
        )
        late.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
            " VALUES (%s, 1, 'requested', 'device_failed', %s, %s)",
            (between, moment, moment),
        )
    routed = _routed_alike(migrated_db, scene, start)
    assert [item.event_id for item in routed.pending] == [str(scene.later)]


def test_no_start_after_a_main_session_that_has_not_ended(migrated_db: HubDatabase) -> None:
    """Check 3: an earlier main session that has not ended (here `idle`, holding an undelivered prompt it hands on to
    nobody) may still end `stopping` and hand that prompt on through the ended sessions after it; so no session after
    it is recorded as a start, and the routing stays alike after it ends."""
    with migrated_db.admin() as admin:
        at = _since(admin) + timedelta(days=1)
        task, idle, ended, newest, prompt = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
        history = History(tasks=[task])
        for session, state, offset in ((idle, "idle", 0), (ended, "stopped", 10), (newest, "idle", 20)):
            created = at + timedelta(minutes=offset)
            row = {"id": session, "task": task, "created": created, "state": state, "redeliver": None}
            history.sessions.append(row)
            history.transitions.append((session, 1, "requested", None, created))
        history.events.append((task, prompt, at + timedelta(minutes=1)))
        write(admin, history, 800_000)
    with migrated_db.connect(migrated_db.writer_role) as hub:
        assert prompts.record_starts(hub, [task], at + timedelta(minutes=30)) == 0
        hub.commit()
    with migrated_db.admin() as admin:
        admin.execute("UPDATE hub.session SET state = 'stopping' WHERE id = %s", (idle,))
    scene = Scene(task, idle, at, prompt, None)
    assert [item.event_id for item in _routed_alike(migrated_db, scene, newest).pending] == [str(prompt)]


def test_a_start_found_again_with_the_same_fingerprint_is_not_counted(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`record_starts` (and so `route_starts_pass`) counts the rows it really inserted: a start it finds again with the
    same fingerprint is skipped by `ON CONFLICT DO NOTHING` and not counted (here the routing is made to start before
    the stored start again, so it finds that start once more)."""
    scene = _scene(migrated_db, pending=False)
    created = scene.at + timedelta(minutes=5)
    with migrated_db.connect(migrated_db.writer_role) as hub:
        _successor(hub, scene, created, None)
        assert prompts.record_starts(hub, [scene.task], created) == 1
        hub.commit()
        monkeypatch.setattr(
            prompts,
            "STARTS_OF_TASKS_SQL",
            "SELECT w.task_id, NULL::timestamptz, NULL::uuid FROM unnest(%s::uuid[]) AS w(task_id)",
        )
        assert prompts.record_starts(hub, [scene.task], created) == 0
        hub.commit()
        found = hub.execute("SELECT count(*) FROM hub.prompt_route_start WHERE task_id = %s", (scene.task,)).fetchone()
    assert found == (1,)


def test_a_start_whose_prompt_lock_is_held_is_stored_later(migrated_db: HubDatabase) -> None:
    """A follow-up of another transaction holds the task's prompt lock: `record_starts` skips the task without waiting
    for it; once the lock is free (the follow-up rolled back) the next record stores the start."""
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415

    scene = _scene(migrated_db, pending=False)
    created = scene.at + timedelta(minutes=5)
    with migrated_db.connect(migrated_db.writer_role) as hub:
        start = _successor(hub, scene, created, None)
        hub.commit()
        with migrated_db.admin(autocommit=False) as follow_up:
            follow_up.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(scene.task)))
            assert prompts.record_starts(hub, [scene.task], created) == 0
            hub.commit()
            follow_up.rollback()
        assert prompts.record_starts(hub, [scene.task], created) == 1
        hub.commit()
    assert _routed_alike(migrated_db, scene, start).pending == ()
