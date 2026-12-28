"""U-HUB-capacity (ADR-631 implementation step 3): a task moves off a device short of room while another has room.

The scene: the scene's device `S` (short: its capacity warning on and a work start waiting longer than 60 s in its VM
queue), the scene's other device `B` and, where a test needs them, two more devices of the organization. A task is
created on `S` while the others are away. The job `capacity.rebalance`, the prompt path and the end of a released
session run through the hub's real code (the device state, the outbox and the registration through the signed device
clients); the device's answers are outbox items as the runner of step 2 sends them.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import disk, marks, rebalance, room
from agent_hub.capacity import jobs as capacity_jobs
from agent_hub.config import load_config
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.db.pool import transaction
from agent_hub.failover import sweep, watchdog
from agent_hub.http import timing
from agent_hub.monitoring.read import STALE_SECONDS
from agent_hub.operations import placement
from agent_hub.outbox import handlers_session
from agent_hub.outbox.base import PushContext
from agent_hub.outbox.bodies import RawItem, SessionTransitionBody
from agent_hub.scheduler import load, occupancy
from agent_hub.scheduler.core import LOAD_FRESH_SECONDS, Capacity, Placement
from agent_hub.sessions import prompts
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.stream import presence
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import hub_environ
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.outbox.support import Outbox, item
from tests.platform.hub.placement.test_placement import operator_choice
from tests.platform.hub.scheduler.test_runner_version_timing import V7, _copied
from tests.platform.hub.sessions.test_routing_indexes import _nodes, _own_indexes, _reads
from tests.platform.hub.tasks.support import Desk, audit_rows

MIB = 1024 * 1024
SHORT = {
    "vm_memory_budget_mib": 65536,
    "vm_memory_used_mib": 60000,
    "pool_ready": 0,
    "memory_free_mib": 1000,
}
"""A capacity whose warning is on: less than a tenth of the RAM above the reserve is free."""
ROOM = {
    "vm_memory_budget_mib": 32768,
    "vm_memory_used_mib": 8192,
    "pool_ready": 2,
    "memory_free_mib": 40000,
}
"""A capacity whose warning is off."""
WARNING = {"vm_memory_budget_mib": 500000}
"""Over `ROOM`: the capacity warning is on, although the free RAM covers a task."""
CLASS_TYPES = {
    "write": "github.comment",
    "run": "test.run",
    "delegate": "subagent.stop",
    "ask": "human.question",
    "scan": "security.report",
    "review": "review.verdict",
    "merge": "cloudflare.pages_deploy",  # a session never merges (ADR-1433): the hub refuses `github.merge`
}
"""One operation type of every class but `read` (`contracts/ops/classes.json`)."""


class Moves:
    """The scene (module docstring)."""

    def __init__(self, desk: Desk, fleet: Fleet) -> None:
        self.desk = desk
        self.fleet = fleet
        self.outbox = Outbox(desk, fleet)
        self.ops = Ops(self.outbox, fleet)
        self.short = desk.scene.device
        self.room = desk.scene.other_device

    @property
    def context(self) -> Any:
        return self.desk.hub.app.state.hub

    def now(self) -> Any:
        return self.desk.hub.clock()

    def device(self, capacity: dict[str, int] | None = None) -> Actor:
        """A further org device assigned to the workgroup, online with `capacity`."""
        world = self.desk.scene.world
        found = world.device()
        world.join(self.desk.scene.draft, found, wgs={self.desk.wg: "device"})
        self.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", self.desk.org, found.id)
        self.desk.online(found, capacity or ROOM)
        return found

    def queue(
        self, device: Actor, task: str | None = None, *, waited: int = 120, ts: Any = None, since: Any = None
    ) -> None:
        """The device's VM start queue sampled at `ts` (now by default) with one work start of `task` (another task's by
        default) that had waited `waited` s then; `since` replaces the entry's `since` as stored."""
        sampled = ts or self.now()
        entry = {
            "kind": "work",
            "task_id": task or new_id(),
            "memory_mib": 4096,
            "cpus": 2,
            "since": format_time(sampled - timedelta(seconds=waited)) if since is None else since,
            "reason": "memory",
            "hold": False,
        }
        self.desk.execute(
            "INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (device_id) DO UPDATE SET ts = EXCLUDED.ts, counts = EXCLUDED.counts,"
            " entries = EXCLUDED.entries",
            device.id,
            sampled,
            Jsonb({"session": 0, "work": 1, "ci": 0}),
            Jsonb([entry]),
        )

    def make_short(self, device: Actor | None = None, task: str | None = None) -> None:
        found = device or self.short
        self.desk.online(found, SHORT)
        self.queue(found, task)

    def workvm(self, session: str, device: Actor | None = None, mib: int = 4096) -> None:
        """A work VM of the session sampled now with `mib` of RAM."""
        self.desk.execute(
            "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, mem_limit_bytes,"
            " reachable, state) VALUES ('workvm', %s, %s, %s, %s, %s, true, 'running')",
            "wvm-" + new_id().replace("-", "")[-8:],
            self.now(),
            (device or self.short).id,
            session,
            mib * MIB,
        )

    def task(self, *, state: str = "idle", away: tuple[Actor, ...] = ()) -> tuple[str, str]:
        """A task whose main session runs on `S` and is `state` (`idle`, `working`), with a work VM. `S`
        has room while the session is placed there (a full device takes none, ADR-2928), then its capacity from
        before."""
        others = [self.room, *away]
        for other in others:
            self.desk.offline(other)
        stored = "SELECT capacity, updated_at FROM hub.device WHERE id = %s"
        [(capacity, updated)] = self.desk.rows(stored, self.short.id)
        self.desk.set_capacity(self.short, ROOM)
        task, session = self.desk.started()
        self.desk.execute(
            "UPDATE hub.device SET capacity = %s, updated_at = %s WHERE id = %s",
            Jsonb(capacity),
            updated,
            self.short.id,
        )
        self.desk.walk(session, "vm_assigning", "prompt_delivering", "working")
        if state != "working":
            self.desk.transition(session, state)
        for other in others:
            self.desk.online(other, ROOM)
        self.desk.scene.sessions[session] = (task, self.desk.wg)
        self.workvm(session)
        return task, session

    def run(self) -> int:
        return rebalance.run(self.context)

    def mark(self, session: str) -> marks.Mark:
        with self.desk.hub.pool.connection() as connection:
            return marks.mark_of(connection, session)

    def mains(self, task: str) -> list[tuple[str, str, str | None, str | None]]:
        """`(session, state, device, moved_from)` of the task's main sessions, oldest first."""
        return [
            (str(row[0]), row[1], None if row[2] is None else str(row[2]), None if row[3] is None else str(row[3]))
            for row in self.desk.rows(
                "SELECT id, state, device_id, moved_from FROM hub.session WHERE task_id = %s AND depth = 0"
                " ORDER BY created_at, id",
                task,
            )
        ]

    def state(self, device: Actor) -> dict[str, Any]:
        response = self.fleet.client(device).get("/v1/device/state")
        assert response.status_code == 200, response.text
        return dict(response.json())

    def answer(
        self,
        session: str,
        outcome: str,
        device: Actor | None = None,
        *,
        prompt: str | None = None,
        requested: str | None = None,
    ) -> list[tuple[int, str, str | None]]:
        """The device's `session_release` through the outbox; `cutting` names the cut turn's prompt (by default the
        one the hub's request named, as the runner of step 2 answers); every answer echoes the request's
        `requested_at` (by default the current request's)."""
        found = device or self.short
        seq = self.outbox.position(found) + 1
        current = self.mark(session).requested_at
        echoed = requested or format_time(self.now() if current is None else current)
        body: dict[str, Any] = {
            "session_id": session,
            "outcome": outcome,
            "at": self.outbox.now(-0.04),
            "requested_at": echoed,
        }
        if outcome == "cutting":
            body["prompt_event_id"] = prompt or self.mark(session).prompt_event_id
        return self.outbox.statuses(item(seq, "session_release", body), device=found)

    def end(self, session: str, device: Actor | None = None, *, cut: str | None = None) -> None:
        """The device ends a released session: `stopping` and `stopped` with `device_short` through the outbox; the end
        of a cut session names `cut` and the cut turn's prompt (`cut`)."""
        found = device or self.short
        seq = self.outbox.position(found) + 1
        extra = {} if cut is None else {"cut": True, "prompt_event_id": cut}
        statuses = self.outbox.statuses(
            self.outbox.transition(seq, session, "stopping", marks.REASON),
            self.outbox.transition(seq + 1, session, "stopped", marks.REASON, **extra),
            device=found,
        )
        assert [status for _seq, status, _error in statuses] == ["ok", "ok"], statuses

    def idle(self, session: str, device: Actor | None = None) -> None:
        """The device reports the end of a turn: `idle` through the outbox, so the handler computes the room of a task
        with `move_after_turn` before the transition takes its locks (`rebalance.prepare_after_turn`)."""
        found = device or self.short
        statuses = self.outbox.statuses(
            self.outbox.transition(self.outbox.position(found) + 1, session, "idle"), device=found
        )
        assert [status for _seq, status, _error in statuses] == ["ok"], statuses

    def routed(self, task: str) -> dict[str, prompts.Routed]:
        with self.desk.hub.pool.connection() as connection:
            return prompts.routing(connection, [task])

    def pending(self, device: Actor) -> list[str]:
        return [entry["event_id"] for entry in self.state(device)["pending_prompts"]]

    def prompt(self, task: str) -> str:
        event = self.desk.prompt_event(self.desk.scene.writer, task)
        response = self.desk.prompt(self.desk.scene.writer, task, event)
        assert response.status_code == 200, response.text
        return str(event["header"]["id"])


@pytest.fixture
def moves(world: World, fleet: Fleet) -> Moves:
    """The scene with both devices online and bound to the org, `S` short (the moves need no gate, ADR-1284)."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, SHORT)
    desk.online(desk.scene.other_device, ROOM)
    return Moves(desk, fleet)


def reconciles(published: MemoryPublisher, device: Actor) -> int:
    return sum(
        1
        for frame in published.items()
        if frame.audience.kind == "device" and str(frame.audience.id) == device.id and frame.frame == "reconcile"
    )


# --- no gate, the job, the device state ---


def test_the_former_gate_is_a_retired_setting() -> None:
    """ADR-1284 (a bug fix never sits behind a switch): `AGENT_HUB_CAPACITY_MOVE` is no setting any more; an older
    configuration that still sets it starts and names it once as retired."""
    found = load_config(hub_environ(AGENT_HUB_CAPACITY_MOVE="1"))
    assert found.retired == ("AGENT_HUB_CAPACITY_MOVE",)
    assert not hasattr(found, "capacity_move")
    assert load_config(hub_environ()).retired == ()


def test_the_transition_body_names_a_cut_only_on_the_end_of_a_move() -> None:
    """`SessionTransitionBody._optional_fields`: `cut` and `prompt_event_id` together, only on the `stopping` and
    `stopped` with `device_short`; the older rules of the body stay (a failed session does not wait, only a failed
    start names its checkpoint)."""
    prompt = "01930031-0000-7000-8000-000000000031"
    base = {"session_id": "01930028-0000-7000-8000-000000000028", "at": "2026-12-05T10:00:00.000Z"}
    for state in ("stopping", "stopped"):
        body = {**base, "state": state, "reason": "device_short", "cut": True, "prompt_event_id": prompt}
        assert SessionTransitionBody.model_validate(body).prompt_event_id == prompt
    wrong: list[dict[str, Any]] = [
        {"state": "stopped", "reason": "device_short", "cut": True},
        {"state": "stopped", "reason": "device_short", "prompt_event_id": prompt},
        {"state": "stopped", "reason": "unassigned", "cut": True, "prompt_event_id": prompt},
        {"state": "idle", "reason": "device_short", "cut": True, "prompt_event_id": prompt},
        {"state": "stopped", "reason": "device_short", "cut": None, "prompt_event_id": None},
        {"state": "failed", "reason": "model_quota_exhausted", "wait_until": "2026-12-05T11:00:00.000Z"},
        {"state": "idle", "reason": None, "restored_object": prompt},
    ]
    for fields in wrong:
        with pytest.raises(ValidationError):
            SessionTransitionBody.model_validate({**base, **fields})


def test_the_job_is_registered() -> None:
    assert [(job.name, job.interval_seconds) for job in capacity_jobs.JOBS] == [("capacity.rebalance", 15.0)]


def test_the_device_state_always_names_the_moves(moves: Moves) -> None:
    """No gate (ADR-1284): every device state carries `capacity_move` and `queue_move`."""
    listed = moves.state(moves.short)
    assert (listed["capacity_move"], listed["queue_move"]) == ({"api": 1}, {"api": 1})


def test_an_idle_task_on_a_short_device_is_asked_to_release(moves: Moves, published: MemoryPublisher) -> None:
    """The job sets the mark with the target, lists `release` to the device and tells it; the task keeps its state
    and its next round asks nothing more."""
    task, session = moves.task()
    moves.make_short()
    published.clear()
    assert moves.run() == 1
    found = moves.mark(session)
    assert (found.open, found.target, found.cut, found.prompt_event_id) == (True, moves.room.id, False, None)
    assert reconciles(published, moves.short) == 1
    listed = moves.state(moves.short)
    assert [entry.get("release") for entry in listed["sessions"]] == [
        {
            "reason": "device_short",
            "within_s": marks.RELEASE_TIMEOUT,
            "cut": False,
            "requested_at": format_time(moves.desk.hub.clock()),
        }
    ]
    assert moves.desk.task(task)["state"] == "idle"
    assert moves.run() == 0


def test_a_device_that_is_not_short_keeps_its_tasks(moves: Moves) -> None:
    """Over the bound without a slow work start, a slow start without being over the bound, a stale queue, or a work
    start that waits less than 60 s: nothing moves."""
    _task, session = moves.task()
    moves.queue(moves.short)
    moves.desk.online(moves.short, ROOM)
    assert moves.run() == 0
    moves.desk.online(moves.short, SHORT)
    moves.queue(moves.short, waited=30)
    assert moves.run() == 0
    moves.queue(moves.short, ts=moves.now() - timedelta(seconds=120))
    assert moves.run() == 0
    moves.desk.execute("DELETE FROM hub.device_vm_queue WHERE device_id = %s", moves.short.id)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None


def _short_now(moves: Moves) -> tuple[bool, set[str]]:
    """`room.is_short` and `room.waiting_work` of `S` as the hub reads it now."""
    with moves.desk.hub.pool.connection() as connection:
        found = room.device(connection, moves.short.id, moves.now())
    return room.is_short(found), room.waiting_work(found.queue)


def test_a_queue_entry_is_judged_as_the_scheduler_judges_it(moves: Moves) -> None:
    """Review 2 of ebf0ca3: each entry is judged by `room.waited_long` - aged at the sample's `ts`, not
    the hub's clock, and an unreadable `since` (an impossible date the outbox body accepts) proves no wait and never
    raises, so neither the round nor a prompt fails; the other entries are still judged. Entries that are no list prove
    no wait either."""
    task, session = moves.task()
    moves.desk.online(moves.short, SHORT)
    moves.queue(moves.short, task, since="2026-02-31T00:00:00.000Z")
    assert _short_now(moves) == (False, set())
    assert moves.run() == 0
    moves.prompt(task)
    assert moves.mark(session).requested_at is None
    # waited 30 s when the device sampled it 50 s ago: 80 s by the hub's clock, still no slow start
    moves.queue(moves.short, task, waited=30, ts=moves.now() - timedelta(seconds=50))
    assert _short_now(moves) == (False, set())
    broken = {"kind": "work", "task_id": task, "since": "2026-02-31T00:00:00.000Z"}
    slow = {"kind": "work", "task_id": None, "since": format_time(moves.now() - timedelta(seconds=120))}
    assert room.slow_work((moves.now(), {"work": [slow]})) == []
    moves.desk.execute(
        "UPDATE hub.device_vm_queue SET ts = %s, entries = %s WHERE device_id = %s",
        moves.now(),
        Jsonb([broken, slow]),
        moves.short.id,
    )
    assert _short_now(moves) == (True, set())
    assert moves.run() == 1  # the round passes the unreadable entry over and asks the idle session
    assert moves.mark(session).target == moves.room.id


SAMPLED = parse_time("2026-12-07T12:00:00.000Z")
LONG = {"kind": "work", "since": "2026-12-07T11:58:00.000Z"}
CI_LONG = {**LONG, "kind": "ci"}
WORK_AND_CI = frozenset({"work", "ci"})


@pytest.mark.parametrize(
    ("entry", "kinds", "slow"),
    [
        (LONG, room.WORK_KINDS, True),
        ({**LONG, "since": "2026-12-07T11:59:00.000Z"}, room.WORK_KINDS, False),  # 60 s: not longer than the bound
        ({**LONG, "since": "2026-12-07T11:58:59.999Z"}, room.WORK_KINDS, True),
        (CI_LONG, room.WORK_KINDS, False),  # a test run waits behind work starts only
        (CI_LONG, WORK_AND_CI, True),  # a CI check waits behind work and CI starts
        (LONG, frozenset({"ci"}), False),
        ({**CI_LONG, "since": "2026-12-07T11:59:30.000Z"}, WORK_AND_CI, False),
        ({**LONG, "since": "2026-02-31T00:00:00.000Z"}, room.WORK_KINDS, False),  # an impossible date
        ({**LONG, "since": 5}, room.WORK_KINDS, False),
        ({"kind": "work"}, room.WORK_KINDS, False),
        ("work", room.WORK_KINDS, False),
        (None, room.WORK_KINDS, False),
    ],
)
def test_waited_long_counts_the_kinds_it_is_given_and_never_raises(
    entry: object, kinds: frozenset[str], slow: bool
) -> None:
    """One entry of a queue is slow when it is a start of one of the kinds asked for that had waited longer than
    `SLOW_QUEUE_SECONDS` at the sample; an entry of another shape or with an unreadable `since` proves no wait."""
    assert room.waited_long(SAMPLED, entry, kinds) is slow
    assert bool(room.slow_work((SAMPLED, [entry]), kinds)) is slow
    assert room.slow_work(None, kinds) == []


OUT_OF_RANGE = ("9999-12-31T23:59:59.999Z", "0001-01-01T00:00:00.000Z", "2999-01-01T00:00:00.000Z")
"""Sample times the outbox's pattern accepts that lie far outside the stale bound of the hub's clock."""


def _queues(moves: Moves, *devices: Actor) -> dict[str, room.Queue]:
    """`room.fresh_queues` of the devices as the hub reads them now, by device ID."""
    with moves.desk.hub.pool.connection() as connection:
        found = room.fresh_queues(connection, [UUID(device.id) for device in devices], moves.now())
    return {str(device_id): queue for device_id, queue in found.items()}


def test_a_sample_is_fresh_within_the_stale_bound_behind_or_ahead(moves: Moves) -> None:
    """A queue counts while its sample lies within the monitoring's stale bound of the hub's clock, behind or ahead
    (`room.fresh_queues`); the row of a device that reported none is absent, and a stale row of one device changes
    nothing for another."""
    moves.desk.online(moves.short, SHORT)
    moves.queue(moves.room)
    assert set(_queues(moves, moves.short, moves.room)) == {moves.room.id}
    shifts = ((-STALE_SECONDS, True), (-STALE_SECONDS - 1, False), (STALE_SECONDS, True), (STALE_SECONDS + 1, False))
    for shift, fresh in shifts:
        sampled = moves.now() + timedelta(seconds=shift)
        moves.queue(moves.short, waited=900, ts=sampled)
        found = _queues(moves, moves.short, moves.room)
        assert set(found) == ({moves.short.id, moves.room.id} if fresh else {moves.room.id}), shift
        assert _short_now(moves)[0] is fresh, shift
        if fresh:
            assert found[moves.short.id][0] == sampled
            assert isinstance(found[moves.short.id][1], list)


@pytest.mark.parametrize("ts", OUT_OF_RANGE)
def test_a_sample_time_out_of_range_never_breaks_a_round_or_a_prompt(moves: Moves, ts: str) -> None:
    """The outbox accepts any `ts` of its pattern. The database judges the stored time, so such a row is no fresh
    queue: its device is not short, neither the round nor a prompt raises or asks for a release, and the row of
    another device is judged as before."""
    task, session = moves.task()
    moves.make_short()
    moves.queue(moves.room)
    moves.desk.execute("UPDATE hub.device_vm_queue SET ts = %s::timestamptz WHERE device_id = %s", ts, moves.short.id)
    assert set(_queues(moves, moves.short, moves.room)) == {moves.room.id}
    assert _short_now(moves) == (False, set())
    assert moves.run() == 0
    moves.prompt(task)
    assert moves.mark(session).requested_at is None


def test_no_device_with_room_keeps_the_task(moves: Moves) -> None:
    """The other device has no free RAM either, or too little for a session VM."""
    _task, session = moves.task()
    moves.make_short()
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 0})
    assert moves.run() == 0
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 2000})
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None


def test_a_device_closed_for_new_sessions_has_no_room(moves: Moves) -> None:
    """A device a platform operator closed (`device.placement_paused_at`, ADR-075 addendum 11) counts as offline for
    the scheduler and is no target of a move off a short device; opened again, it is."""
    _task, session = moves.task()
    moves.make_short()
    moves.desk.execute(
        "UPDATE hub.device SET placement_paused_at = now(), placement_paused_by = %s,"
        " placement_pause_reason = 'maintenance' WHERE id = %s",
        new_id(),
        moves.room.id,
    )
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    moves.desk.execute(
        "UPDATE hub.device SET placement_paused_at = NULL, placement_paused_by = NULL,"
        " placement_pause_reason = NULL WHERE id = %s",
        moves.room.id,
    )
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


def test_a_disconnected_short_device_is_not_asked(moves: Moves) -> None:
    """A short device whose connection ended keeps its presence row with a fresh heartbeat and `disconnected_at`
    (hub migration `0095_device_presence_kept`): it is offline, so the job asks it nothing; connected again, it is
    asked."""
    _task, session = moves.task()
    moves.make_short()
    moves.desk.offline(moves.short)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    moves.make_short()
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


def test_a_slow_work_start_or_a_full_load_alone_does_not_make_a_device_short(moves: Moves) -> None:
    """Short is the capacity warning with a slow work start (ADR-631 section 1 as ADR-819 amended it): while the
    warning is off, a slow work start does not make the device short, whatever its load score - the score orders the
    devices for a new session and is no part of short -, and neither do starts in flight on it; with the warning on,
    the task moves."""
    _task, session = moves.task()
    moves.desk.online(moves.short, ROOM, load=(100, 100))
    moves.queue(moves.short)
    assert _short_now(moves)[0] is False
    assert moves.run() == 0
    moves.desk.offline(moves.room)
    moves.desk.started()  # a start in flight on `S`
    moves.desk.online(moves.room, ROOM)
    assert _short_now(moves)[0] is False
    assert moves.run() == 0
    moves.desk.online(moves.short, {**ROOM, **WARNING}, load=(5, 5))
    assert _short_now(moves)[0] is True
    assert moves.run() == 1
    assert moves.mark(session).requested_at is not None


def test_a_device_without_a_fresh_score_is_no_room_and_a_warning_alone_is_no_lack_of_it(moves: Moves) -> None:
    """A candidate has room only while it is eligible for the task as the scheduler judges it - its load score is
    fresh (ADR-819 section 6). Its capacity warning alone keeps nothing off it: its really free RAM covers the task
    (ADR-2928)."""
    _task, session = moves.task()
    moves.make_short()
    moves.desk.execute(
        "UPDATE hub.device SET load_measured_at = %s WHERE id = %s",
        moves.now() - timedelta(seconds=LOAD_FRESH_SECONDS + 1),
        moves.room.id,
    )
    assert moves.run() == 0  # its score is stale: nothing is known about its load
    assert moves.mark(session).requested_at is None
    moves.desk.online(moves.room, {**ROOM, **WARNING}, load=(100, 100))  # a fresh score, however high
    with moves.desk.hub.pool.connection() as connection:
        assert room.device(connection, moves.room.id, moves.now()).capacity.low
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


# --- what keeps a task between its turns (section 2 and 5) ---


def test_a_task_chosen_onto_the_short_device_moves_like_any_other(moves: Moves) -> None:
    """Rule E-78 point 6: a device an operator chose binds nothing; the task leaves the short device."""
    task, session = moves.task()
    operator_choice(moves.desk, moves.fleet, task, moves.short.id)
    moves.make_short()
    with moves.desk.hub.pool.connection() as connection:
        assert marks.bound_to_device(connection, task, session) is None
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


def test_a_dedicated_mac_keeps_the_task_until_it_is_released(moves: Moves) -> None:
    _task, session = moves.task(state="working")
    operation, _answer = moves.ops.decide(session, "mac.request")
    moves.ops.finish(operation)
    moves.desk.transition(session, "idle")
    moves.make_short()
    assert moves.run() == 0
    moves.desk.transition(session, "working")
    moves.desk.hub.clock.advance(1)
    released, _answer = moves.ops.decide(session, "mac.release")
    moves.ops.finish(released)
    moves.desk.transition(session, "idle")
    assert moves.run() == 1
    assert moves.mark(session).open


def test_the_main_orchestrator_keeps_its_task(moves: Moves) -> None:
    task, session = moves.task()
    moves.make_short()
    with moves.desk.hub.pool.connection() as connection:
        found = marks.bound_to_device(connection, task, session)
    assert found is None
    moves.desk.execute(
        "INSERT INTO hub.hosted_orchestrator (user_id, task_id, created_at) VALUES (%s, %s, %s)",
        moves.desk.scene.writer.id,
        task,
        moves.now(),
    )
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None


def test_an_operation_in_progress_keeps_the_task(moves: Moves) -> None:
    _task, session = moves.task(state="working")
    operation, _answer = moves.ops.decide(session, "test.run")
    moves.desk.transition(session, "idle")
    moves.make_short()
    assert moves.run() == 0
    moves.ops.finish(operation)
    assert moves.run() == 1


def test_a_waiting_subagent_keeps_the_task(moves: Moves) -> None:
    """A subagent whose turn runs (`working`, `resuming`) keeps the task; one that waits idle does not."""
    task, session = moves.task()
    child = new_id()
    moves.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'working', %s)",
        child,
        task,
        moves.desk.org,
        moves.desk.wg,
        moves.desk.scene.writer.id,
        moves.short.id,
        session,
        moves.now(),
    )
    moves.make_short()
    assert moves.run() == 0
    moves.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", child)
    assert moves.run() == 1


def test_a_working_session_without_a_waiting_start_keeps_the_task(moves: Moves) -> None:
    _task, session = moves.task(state="working")
    moves.make_short()
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None


@pytest.mark.parametrize("reason", ["job", "attached_terminal", "held_continuation"])
def test_the_device_answers_busy_and_the_task_stays(moves: Moves, published: MemoryPublisher, reason: str) -> None:
    """A job in a work VM, a terminal attached or a continuation the runner holds: only the device knows them, and it
    answers `busy` (section 3 step 2). The mark is cleared, the held-back prompt goes to the old session with a
    reconcile hint, operations are accepted again, and the task stays; no cooldown starts (nothing moved): the job
    asks again once `marks.BUSY_WAIT` passed, no round earlier."""
    del reason  # the device's reason is not part of its answer
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    follow = moves.prompt(task)
    assert follow not in moves.pending(moves.short)
    published.clear()
    assert moves.answer(session, "busy") == [(moves.outbox.position(moves.short), "ok", None)]
    assert not moves.mark(session).open
    assert moves.mark(session).outcome == "busy"
    assert follow in moves.pending(moves.short)
    assert reconciles(published, moves.short) == 1
    assert "release" not in moves.state(moves.short)["sessions"][0]
    assert len(moves.mains(task)) == 1
    # a second answer of the same request changes nothing
    moves.answer(session, "releasing")
    assert moves.mark(session).outcome == "busy"
    assert moves.desk.rows("SELECT moved_at FROM hub.task WHERE id = %s", task) == [(None,)]

    def later(seconds: float) -> int:
        moves.desk.hub.clock.advance(seconds)
        moves.desk.online(moves.room, ROOM)
        moves.desk.online(moves.short, SHORT)
        moves.queue(moves.short)
        return moves.run()

    wait = marks.BUSY_WAIT.total_seconds()
    assert later(rebalance.INTERVAL_SECONDS) == 0
    assert later(wait - rebalance.INTERVAL_SECONDS - 1) == 0
    assert later(1) == 1


def test_the_wait_after_busy_counts_from_the_answer_also_under_the_locks(moves: Moves) -> None:
    """The device may answer up to `RELEASE_TIMEOUT` after the request: `marks.BUSY_WAIT` counts from the answer. A
    round that listed the session before the answer does not ask it either (`rebalance.consider`, under the locks)."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1

    def later(seconds: float) -> None:
        moves.desk.hub.clock.advance(seconds)
        moves.desk.online(moves.room, ROOM)
        moves.desk.online(moves.short, SHORT)

    def consider() -> bool:
        with transaction(moves.desk.hub.pool) as connection:
            device = room.device(connection, moves.short.id, moves.now())
            pair = (UUID(task), UUID(session))
            online = moves.context.config.device_online_seconds
            return rebalance.consider(connection, device, pair, moves.now(), online=online, effects=Effects())

    later(marks.RELEASE_TIMEOUT)
    moves.answer(session, "busy")
    assert consider() is False
    later(marks.BUSY_WAIT.total_seconds() - 1)
    assert (moves.run(), consider()) == (0, False)
    later(1)
    assert consider() is True


def test_a_task_that_waits_for_its_move_after_a_turn_is_asked_again_at_once_after_busy(moves: Moves) -> None:
    """`marks.BUSY_WAIT` keeps only a session that rests: a task with `move_after_turn` is asked in the next round."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    moves.answer(session, "busy")
    moves.desk.hub.clock.advance(rebalance.INTERVAL_SECONDS)
    moves.make_short()
    assert moves.run() == 0
    moves.desk.execute("UPDATE hub.task SET move_after_turn = %s WHERE id = %s", moves.now(), task)
    assert moves.run() == 1


def test_an_answer_to_an_earlier_request_changes_nothing(moves: Moves) -> None:
    """Every answer echoes its request's `requested_at` (#667): after `busy` the job asks again with a new
    `requested_at`; a late answer that echoes the first request is not taken for the current one."""
    _task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    first = format_time(moves.mark(session).requested_at or moves.now())
    moves.answer(session, "busy")
    moves.desk.hub.clock.advance(marks.BUSY_WAIT.total_seconds())
    moves.desk.online(moves.room, ROOM)
    moves.desk.online(moves.short, SHORT)
    moves.queue(moves.short)
    assert moves.run() == 1
    assert format_time(moves.mark(session).requested_at or moves.now()) != first
    assert moves.answer(session, "releasing", requested=first)[0][1] == "ok"
    assert (moves.mark(session).open, moves.mark(session).outcome) == (True, None)
    moves.answer(session, "releasing")
    assert moves.mark(session).outcome == "releasing"


def test_the_job_moves_a_task_at_most_once_in_thirty_minutes(moves: Moves) -> None:
    """Only a move starts the cooldown: the task moved to `B`, `B` becomes short and `S` has room; the job leaves the
    task on `B` for 30 minutes, then asks again. A prompt does not wait for the cooldown."""
    task, session = moves.task()
    moves.make_short()
    moves.prompt(task)
    moves.answer(session, "releasing")
    moves.end(session)
    moved = moves.mains(task)[1][0]
    assert moves.desk.rows("SELECT moved_at IS NOT NULL FROM hub.task WHERE id = %s", task) == [(True,)]
    moves.desk.walk(moved, "vm_assigning", "prompt_delivering", "working", "idle", device=moves.room)
    moves.workvm(moved, moves.room)

    def round_on_b() -> int:
        moves.desk.online(moves.room, SHORT)
        moves.desk.online(moves.short, ROOM)
        moves.queue(moves.room)
        return moves.run()

    assert round_on_b() == 0
    moves.desk.hub.clock.advance(marks.MOVE_COOLDOWN.total_seconds() - 60)
    moves.workvm(moved, moves.room)
    assert round_on_b() == 0
    moves.desk.hub.clock.advance(61)
    moves.workvm(moved, moves.room)
    assert round_on_b() == 1


def test_an_answer_without_a_request_changes_nothing(moves: Moves) -> None:
    task, session = moves.task()
    assert moves.answer(session, "busy")[0][1] == "ok"
    assert moves.mark(session).requested_at is None
    assert len(moves.mains(task)) == 1


# --- the timeout, held-back prompts and refused operations (section 3 steps 1 and 5) ---


def test_a_timeout_delivers_the_held_back_prompt_to_the_old_session(moves: Moves, published: MemoryPublisher) -> None:
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    follow = moves.prompt(task)
    assert follow not in moves.pending(moves.short)
    moves.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW - 1)
    moves.desk.online(moves.short, SHORT)
    moves.run()
    assert moves.mark(session).open
    moves.desk.hub.clock.advance(2)
    moves.desk.online(moves.short, SHORT)
    published.clear()
    moves.run()
    assert not moves.mark(session).open
    assert follow in moves.pending(moves.short)
    assert reconciles(published, moves.short) >= 1
    assert [row[0] for row in moves.mains(task)] == [session]
    # no cooldown after a timeout: the next round asks again
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)
    moves.queue(moves.short)
    assert moves.run() == 1


def test_a_held_back_prompt_is_withdrawn_once_the_device_holds_it_again(moves: Moves) -> None:
    """While the hub holds a prompt back the device does not hold it: it is not pending there
    (`prompts.device_pending`), and a withdrawal report for it confirms nothing (`prompts.device_holder`). After
    `busy` the device lists it with its withdrawal and confirms it."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    follow = moves.prompt(task)
    # the device announced `prompt.withdraw` on its live channel (`agent_hub.device.features`)
    moves.desk.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", ["prompt.withdraw", "capacity.move"], moves.short.id
    )
    response = moves.desk.scene.writer.browser.post(f"/v1/tasks/{task}/prompts/{follow}/withdraw", json={})
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "withdrawing"
    with moves.desk.hub.pool.connection() as connection:
        assert prompts.device_pending(connection, moves.short.id) == []
        assert prompts.device_holder(connection, moves.short.id, task, follow) is None
    report = moves.outbox.audit(
        moves.outbox.position(moves.short) + 1,
        "session.prompt_withdrawn",
        {},
        target_kind="event",
        target_id=follow,
    )
    assert moves.outbox.statuses(report)[0][1] == "ok"
    assert moves.desk.rows("SELECT withdrawn_at FROM hub.prompt_withdrawal WHERE event_id = %s", follow) == [(None,)]
    moves.answer(session, "busy")
    assert moves.state(moves.short)["prompt_queue"]["withdrawn"] == [follow]
    with moves.desk.hub.pool.connection() as connection:
        assert prompts.device_pending(connection, moves.short.id) == [follow]
        assert prompts.device_holder(connection, moves.short.id, task, follow) == session
    report = moves.outbox.audit(
        moves.outbox.position(moves.short) + 1,
        "session.prompt_withdrawn",
        {},
        target_kind="event",
        target_id=follow,
    )
    assert moves.outbox.statuses(report)[0][1] == "ok"
    assert moves.desk.rows(
        "SELECT withdrawn_at IS NOT NULL FROM hub.prompt_withdrawal WHERE event_id = %s", follow
    ) == [(True,)]


def test_the_job_never_waits_on_a_row_another_writer_holds(moves: Moves) -> None:
    """A task row held by another transaction is skipped (`SKIP LOCKED`) by the request and by the timeout, and taken
    at the next round."""
    task, session = moves.task()
    moves.make_short()
    with moves.desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT id FROM hub.task WHERE id = %s FOR UPDATE", (task,))
        assert moves.run() == 0
    assert moves.run() == 1
    moves.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    moves.desk.online(moves.short, SHORT)
    with moves.desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT id FROM hub.task WHERE id = %s FOR UPDATE", (task,))
        moves.run()
        assert moves.mark(session).open
    moves.run()
    assert not moves.mark(session).open
    with transaction(moves.desk.hub.pool) as connection:
        assert marks.expire(connection, UUID(new_id()), moves.now(), Effects()) is False


def test_a_prompt_while_the_task_is_busy_is_delivered_as_today(moves: Moves) -> None:
    task, session = moves.task(state="working")
    moves.ops.decide(session, "test.run")
    moves.desk.transition(session, "idle")
    moves.make_short()
    follow = moves.prompt(task)
    assert moves.mark(session).requested_at is None
    assert follow in moves.pending(moves.short)


def test_the_end_of_a_turn_reads_the_mark_again_under_the_locks(moves: Moves) -> None:
    """An `idle` of a task without `move_after_turn` computes no room and asks nothing; a `move_after_turn` cleared
    after the handler computed the room (`prepare_after_turn`) asks nothing under the transition's locks
    (`after_turn`)."""
    task, session = moves.task(state="working")
    moves.make_short()
    moves.idle(session)
    assert moves.mark(session).requested_at is None
    moves.desk.execute("UPDATE hub.task SET move_after_turn = %s WHERE id = %s", moves.now(), task)
    with transaction(moves.desk.hub.pool) as connection:
        online = moves.context.config.device_online_seconds
        prepared = rebalance.prepare_after_turn(connection, session, moves.now(), online=online)
        assert prepared is not None
        assert prepared.plan is not None
        connection.execute("UPDATE hub.task SET move_after_turn = NULL WHERE id = %s", (task,))
        row = connection.execute(
            "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s", (task,)
        ).fetchone()
        assert row is not None
        found = SimpleNamespace(id=UUID(session), device_id=UUID(moves.short.id))
        assert rebalance.after_turn(connection, TaskRow(*row), found, prepared, Effects()) is False
    assert moves.mark(session).requested_at is None


def test_a_turn_that_ends_while_the_task_is_busy_waits_for_the_round(moves: Moves) -> None:
    """The flag of ADR-631 stays for the next round. The capacity warning of `B` is on: it has room, but it is not
    clearly less strained than `S`, so the queue rule's early move takes no part."""
    task, session, _prompt = _cut_scene(moves)
    moves.desk.online(moves.room, {**ROOM, **WARNING})
    moves.desk.hub.clock.advance(1)
    moves.ops.decide(session, "test.run")
    assert moves.run() == 0
    moves.idle(session)
    assert moves.mark(session).requested_at is None
    assert moves.desk.rows("SELECT move_after_turn IS NOT NULL FROM hub.task WHERE id = %s", task) == [(True,)]


def test_an_operation_that_arrives_while_the_mark_is_set_is_refused(moves: Moves) -> None:
    """The registration call fails with `503 unavailable` (`detail.reason` `device_short`, `Retry-After`): no
    operation (no `rejected` one either) and no params event is stored, so the bound of a cut never counts it; the same
    registration is accepted once the device answered `busy`."""
    _task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    body = moves.ops.request(session, "github.comment")
    response = moves.ops.register(body)
    assert response.status_code == 503, response.text
    assert response.json() == {"error": "unavailable", "detail": {"reason": "device_short"}}
    assert response.headers["Retry-After"] == str(marks.RETRY_AFTER_SECONDS)
    assert moves.desk.rows("SELECT 1 FROM hub.operation WHERE id = %s", body["operation_id"]) == []
    assert moves.desk.rows("SELECT 1 FROM hub.event WHERE id = %s", body["params_event"]["header"]["id"]) == []
    moves.answer(session, "busy")
    again = moves.ops.register(body)
    assert again.status_code == 200, again.text
    assert again.json()["state"] == "accepted"


def test_operations_are_refused_while_the_session_is_stopping_for_the_move(moves: Moves) -> None:
    _task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    moves.answer(session, "releasing")
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopping", marks.REASON))
    # the mark aside: `stopping` with `device_short` alone holds the task's operations
    moves.desk.execute("UPDATE hub.session SET release_closed_at = %s WHERE id = %s", moves.now(), session)
    response = moves.ops.register(moves.ops.request(session, "github.comment"))
    assert response.status_code == 503, response.text


# --- the end of a released session (section 3 step 4, section 4) ---


def test_a_prompt_during_the_request_starts_the_new_main_session_at_the_end(
    moves: Moves, fleet: Fleet, published: MemoryPublisher
) -> None:
    """The prompt asks for the release at once (no round), is held back, and the end creates exactly one next session
    on the target that restores from the released one (`resume_from`) and takes the prompt; `task.moved` is
    written."""
    task, session = moves.task()
    moves.make_short()
    follow = moves.prompt(task)
    assert moves.mark(session).open
    assert moves.mark(session).target == moves.room.id
    assert follow not in moves.pending(moves.short)
    assert len(moves.mains(task)) == 1
    assert moves.answer(session, "releasing")[0][1] == "ok"
    moves.end(session)
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]
    successor = found[1][0]
    listed = moves.state(moves.room)
    assert [(entry["session_id"], entry.get("resume_from")) for entry in listed["sessions"]] == [(successor, session)]
    assert [entry["event_id"] for entry in listed["pending_prompts"]] == [follow]
    moved = audit_rows(moves.desk, "task.moved")
    assert [row[3] for row in moved] == [
        {"from_device": moves.short.id, "to_device": moves.room.id, "reason": "device_short", "cut": False}
    ]
    assert not moves.mark(session).open


def test_also_a_session_that_never_delivered_a_prompt_gets_its_next_session(moves: Moves) -> None:
    """A main session that started and waits without having taken its first prompt: carry-over would start nothing
    (it needs a delivered prompt), the end of a move does."""
    moves.desk.offline(moves.room)
    moves.desk.online(moves.short, ROOM)  # a full device takes no session (ADR-2928)
    task, session = moves.desk.started()
    moves.desk.walk(session, "vm_assigning", "prompt_delivering", "idle")
    moves.desk.online(moves.room, ROOM)
    moves.workvm(session)
    moves.make_short()
    assert moves.run() == 1
    moves.answer(session, "releasing")
    moves.end(session)
    found = moves.mains(task)
    assert len(found) == 2
    assert [p.event_id for p in moves.routed(task)[found[1][0]].pending] == [
        p.event_id for p in moves.routed(task)[session].pending
    ]


def test_without_undelivered_prompts_no_session_is_created(moves: Moves) -> None:
    """The task shows `idle`, and the move shows at once (ADR-631 section 9): `task.moved` from the device it left to
    the stored target, with the job's cooldown. Its next follow-up creates the new main session there, continuing the
    move (`moved_from`), and writes no second row."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    moves.answer(session, "releasing")
    moves.end(session)
    assert [row[1] for row in moves.mains(task)] == ["stopped"]
    assert moves.desk.task(task)["state"] == "idle"
    detail = {"from_device": moves.short.id, "to_device": moves.room.id, "reason": "device_short", "cut": False}
    assert [(row[2], row[3]) for row in audit_rows(moves.desk, "task.moved")] == [(task, detail)]
    assert moves.desk.rows(
        "SELECT session_id::text FROM hub.audit WHERE action = 'task.moved' AND task_id = %s", task
    ) == [(session,)]
    assert moves.desk.rows("SELECT moved_at IS NOT NULL FROM hub.task WHERE id = %s", task) == [(True,)]
    moves.prompt(task)
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]
    assert [row[3] for row in audit_rows(moves.desk, "task.moved")] == [detail]


def test_without_a_stored_target_the_follow_up_names_the_move(moves: Moves) -> None:
    """The mark was cleared by the timeout and the late `releasing` and end bring no prompt: there is no stored target
    and no next session, so the end writes no row; the next follow-up places the new main session on a device with room
    and writes `task.moved` with that device (the web shows the newest row of the task)."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    moves.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)
    moves.run()
    assert not moves.mark(session).open
    moves.answer(session, "releasing")
    moves.end(session)
    assert audit_rows(moves.desk, "task.moved") == []
    moves.desk.online(moves.room, ROOM)
    moves.prompt(task)
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]
    assert [row[3] for row in audit_rows(moves.desk, "task.moved")] == [
        {"from_device": moves.short.id, "to_device": moves.room.id, "reason": "device_short", "cut": False}
    ]
    # a later follow-up of the same task is no move any more
    moves.desk.hub.clock.advance(1)
    moves.prompt(task)
    assert len(audit_rows(moves.desk, "task.moved")) == 1


def test_a_follow_up_that_finds_no_device_names_no_move_yet(moves: Moves) -> None:
    """No stored target and no device online when the follow-up comes: the new main session waits for a device and no
    `task.moved` is written for a placement that did not happen."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    moves.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    moves.desk.online(moves.short, SHORT)
    moves.run()
    moves.answer(session, "releasing")
    moves.end(session)
    moves.desk.offline(moves.room)
    moves.desk.offline(moves.short)
    moves.prompt(task)
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found] == [
        ("stopped", moves.short.id, None),
        ("requested", None, session),
    ]
    assert audit_rows(moves.desk, "task.moved") == []


def test_ends_and_follow_ups_without_a_move_write_no_row(moves: Moves) -> None:
    """A session the device stops with nothing pending creates no next session; a follow-up after it, and after a
    person's stop, is placed as today and names no move."""
    task, session = moves.task()
    moves.desk.transition(session, "stopped")
    assert [row[1] for row in moves.mains(task)] == ["stopped"]
    moves.desk.hub.clock.advance(1)
    moves.prompt(task)
    found = moves.mains(task)
    assert [(row[1], row[3]) for row in found] == [("stopped", None), ("requested", None)]
    assert audit_rows(moves.desk, "task.moved") == []


def test_a_follow_up_between_releasing_and_stopped_yields_exactly_one_next_session(moves: Moves) -> None:
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    moves.answer(session, "releasing")
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopping", marks.REASON))
    follow = moves.prompt(task)
    assert len(moves.mains(task)) == 1
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopped", marks.REASON))
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found[1:]] == [("requested", moves.room.id, session)]
    assert moves.state(moves.room)["sessions"][0]["resume_from"] == session
    assert [p.event_id for p in moves.routed(task)[found[1][0]].pending] == [follow]


def _running_only(moves: Moves, task: str) -> tuple[Any, str]:
    """A prompt with `running_only` (ADR-706, a Telegram text) and its event ID."""
    event = moves.desk.prompt_event(moves.desk.scene.writer, task)
    body = {"event": event, "running_only": True}
    response = moves.desk.scene.writer.browser.post(f"/v1/tasks/{task}/prompts", json=body)
    return response, str(event["header"]["id"])


def test_a_running_only_prompt_to_a_waiting_released_session_is_held(moves: Moves) -> None:
    """Review 1 of 1120a1f6: the mark is open while the main session is `idle`, so a `running_only`
    prompt is held like any other (200, no prompt to the device, no session now); the end of the move creates the next
    session, which takes it."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    response, follow = _running_only(moves, task)
    assert response.status_code == 200, response.text
    assert response.json()["session_id"] == session
    assert follow not in moves.pending(moves.short)
    assert [row[1] for row in moves.mains(task)] == ["idle"]
    moves.answer(session, "releasing")
    moves.end(session)
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]
    assert [p.event_id for p in moves.routed(task)[found[1][0]].pending] == [follow]


def test_a_running_only_prompt_to_a_session_stopping_for_the_move_is_refused(moves: Moves) -> None:
    """Review 1 of 1120a1f6: a `running_only` prompt never starts a main session (ADR-706). While the main session is
    `stopping` with `device_short` it is refused (`409 orchestrator_unavailable`, `not_running`) and not held, nothing
    is stored, and the end of the move, which has no other prompt to carry, creates no next main session."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    moves.answer(session, "releasing")
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopping", marks.REASON))
    response, follow = _running_only(moves, task)
    assert (response.status_code, response.json()) == (
        409,
        {"error": "orchestrator_unavailable", "detail": {"reason": "not_running"}},
    )
    assert moves.desk.rows("SELECT count(*) FROM hub.event WHERE id = %s", follow) == [(0,)]
    assert [row[1] for row in moves.mains(task)] == ["stopping"]
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopped", marks.REASON))
    assert [(row[0], row[1]) for row in moves.mains(task)] == [(session, "stopped")]


def test_a_task_closed_during_a_release_creates_no_next_session(moves: Moves) -> None:
    task, session = moves.task()
    moves.make_short()
    moves.prompt(task)
    moves.answer(session, "releasing")
    response = moves.desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert response.status_code == 200, response.text
    moves.end(session)
    assert [row[1] for row in moves.mains(task)] == ["stopped"]
    assert not moves.mark(session).open


def test_a_session_stopped_by_a_person_during_a_release_creates_no_next_session(moves: Moves) -> None:
    task, session = moves.task()
    moves.make_short()
    moves.prompt(task)
    response = moves.desk.scene.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"})
    assert response.status_code == 200, response.text
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopped"))
    assert [row[1] for row in moves.mains(task)] == ["stopped"]
    assert not moves.mark(session).open


def test_a_prompt_after_a_persons_stop_while_stopping_for_the_move_gets_a_session(moves: Moves) -> None:
    """Review 2 of d4ce156: a person stops the session while the device ends it for the move (`stopping` with
    `device_short`). Its end creates no next session after a person's stop (`prompts.carry_over`), so a prompt then is
    not held back: like for every ending session it creates the next main session at once, which takes it, and the
    end creates no further one."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    moves.answer(session, "releasing")
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopping", marks.REASON))
    response = moves.desk.scene.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"})
    assert response.status_code == 200, response.text
    assert moves.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", session) == [
        ("stopping", marks.REASON)
    ]
    with moves.desk.hub.pool.connection() as connection:
        assert marks.held(connection, [session]) == set()
        assert not marks.moving(connection, task)
    follow = moves.prompt(task)
    found = moves.mains(task)
    assert [row[1] for row in found] == ["stopping", "requested"]
    successor = found[1][0]
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopped", marks.REASON))
    assert [(row[0], row[1]) for row in moves.mains(task)] == [(session, "stopped"), (successor, "requested")]
    assert [p.event_id for p in moves.routed(task)[successor].pending] == [follow]
    assert moves.desk.task(task)["state"] != "idle"


def test_the_watchdogs_stalled_end_clears_the_mark_and_creates_the_next_session(moves: Moves) -> None:
    task, session = moves.task()
    moves.make_short()
    follow = moves.prompt(task)
    moves.answer(session, "releasing")
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopping", marks.REASON))
    moves.desk.hub.clock.advance(watchdog.MAX_SECONDS["stopping"] + 1)
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)
    assert watchdog.run(moves.context) == 1
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]
    assert [p.event_id for p in moves.routed(task)[found[1][0]].pending] == [follow]
    assert not moves.mark(session).open


def test_a_device_failure_while_stopping_clears_the_mark_and_creates_the_next_session(moves: Moves) -> None:
    task, session = moves.task()
    moves.make_short()
    follow = moves.prompt(task)
    moves.answer(session, "releasing")
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopping", marks.REASON))
    _fail_short_device(moves)
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]
    assert [p.event_id for p in moves.routed(task)[found[1][0]].pending] == [follow]


def test_a_runner_restart_while_stopping_creates_the_next_session(moves: Moves) -> None:
    """The device restarts while the released session is `stopping` (the hub marked it interrupted while the device
    was away) and reports it `failed` with `device_shutdown`: the restart path makes no successor for a `stopping`
    session (`transitions._continue` answers False), so the carry-over creates the next session on the target."""
    task, session = moves.task()
    moves.make_short()
    follow = moves.prompt(task)
    moves.answer(session, "releasing")
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopping", marks.REASON))
    moves.desk.execute("UPDATE hub.session SET interrupted_at = %s WHERE id = %s", moves.now(), session)
    seq = moves.outbox.position(moves.short) + 1
    assert moves.outbox.statuses(moves.outbox.transition(seq, session, "failed", "device_shutdown")) == [
        (seq, "ok", None)
    ]
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found] == [
        ("failed", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]
    assert [p.event_id for p in moves.routed(task)[found[1][0]].pending] == [follow]
    assert not moves.mark(session).open


def _fail_short_device(moves: Moves) -> None:
    """The short device goes away and stays away beyond the failover deadline; the sweep moves its tasks."""
    window = moves.context.config.device_online_seconds
    moves.desk.hub.clock.advance(window + 1)
    moves.desk.online(moves.room, ROOM)
    with transaction(moves.desk.hub.pool) as connection:
        assert presence.expire(connection, moves.desk.hub.clock(), window) == [UUID(moves.short.id)]
    moves.desk.hub.clock.advance(moves.context.config.device_failover_seconds)
    moves.desk.online(moves.room, ROOM)
    assert sweep.sweep(moves.context) == 1


def test_a_device_failure_after_only_the_stopping_of_a_cut_repeats_the_prompt(moves: Moves) -> None:
    """ADR-631 at 3aa4259e: the `stopping`/`device_short` transition of a cut session names `cut` and
    `prompt_event_id`. The answer `cutting` and the end never reach the hub - the device fails after only the stopping
    did -, and `carry_over` still repeats the cut prompt on the next session, with `failover_of` and `cut`."""
    task, session, prompt = _cut_scene(moves)
    assert moves.run() == 1
    seq = moves.outbox.position(moves.short) + 1
    assert moves.outbox.statuses(
        moves.outbox.transition(seq, session, "stopping", marks.REASON, cut=True, prompt_event_id=prompt)
    ) == [(seq, "ok", None)]
    found = moves.mark(session)
    assert (found.outcome, found.prompt_event_id) == ("cutting", prompt)
    _fail_short_device(moves)
    mains = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in mains] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]
    successor = mains[1][0]
    assert [p.event_id for p in moves.routed(task)[successor].pending] == [prompt]
    row = moves.desk.session(successor)
    assert (row["failover_of"], row["cut"]) == (session, True)
    assert moves.state(moves.room)["failovers"] == [
        {"session_id": successor, "from_session": session, "cancelled_runs": 0, "cut": True}
    ]


def test_a_late_releasing_and_a_late_end_after_the_timeout_still_create_it(moves: Moves) -> None:
    """The mark was cleared and the held-back prompt handed back to the old session; the late answer and end are
    handled like ones in time: the next session takes every undelivered prompt, on the next device with room."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    follow = moves.prompt(task)
    moves.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)
    moves.run()
    assert follow in moves.pending(moves.short)
    moves.answer(session, "releasing")
    moves.end(session)
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found[1:]] == [("requested", moves.room.id, session)]
    assert [p.event_id for p in moves.routed(task)[found[1][0]].pending] == [follow]


def test_at_most_one_next_session_per_release(moves: Moves) -> None:
    task, session = moves.task()
    moves.make_short()
    moves.prompt(task)
    moves.answer(session, "releasing")
    moves.end(session)
    assert len(moves.mains(task)) == 2
    with transaction(moves.desk.hub.pool) as connection:
        locked = connection.execute(
            "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s", (task,)
        ).fetchone()
        assert locked is not None
        again = prompts.carry_over(connection, TaskRow(*locked), UUID(session), moves.now(), Effects(), by_device=False)
    assert again is None
    assert len(moves.mains(task)) == 2


def test_the_next_session_goes_elsewhere_when_the_target_has_no_room_any_more(moves: Moves) -> None:
    """The stored target is tested first; without room the next candidate with room takes the session, else the
    scheduler places it."""
    third = moves.device()
    task, session = moves.task(away=(third,))
    moves.make_short()
    moves.prompt(task)
    assert moves.mark(session).target == moves.room.id
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 0})
    moves.answer(session, "releasing")
    moves.end(session)
    assert moves.mains(task)[1][2] == third.id


def test_without_any_room_at_the_end_the_scheduler_places_the_next_session(moves: Moves) -> None:
    """The target went away: the scheduler places the next session as today (here on the short device itself, the
    only one online, which has RAM again), and no move is written."""
    task, session = moves.task()
    moves.make_short()
    moves.prompt(task)
    moves.desk.offline(moves.room)
    moves.desk.online(moves.short, ROOM)
    moves.answer(session, "releasing")
    moves.end(session)
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found[1:]] == [("requested", moves.short.id, session)]
    assert audit_rows(moves.desk, "task.moved") == []


def test_an_end_without_a_move_is_left_to_carry_over(moves: Moves) -> None:
    """A session the device stops for another reason, without a mark: carry-over starts the next session as today
    (no `moved_from`), and a subagent's end is never a move."""
    task, session = moves.task(state="working")
    child = new_id()
    moves.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'working', %s)",
        child,
        task,
        moves.desk.org,
        moves.desk.wg,
        moves.desk.scene.writer.id,
        moves.short.id,
        session,
        moves.now(),
    )
    moves.desk.transition(child, "stopped")
    moves.desk.hub.clock.advance(1)
    moves.prompt(task)
    moves.desk.transition(session, "stopped")
    found = moves.mains(task)
    assert [(row[1], row[3]) for row in found] == [("stopped", None), ("requested", None)]


def test_a_cut_prompt_that_is_no_longer_delivered_is_not_repeated(moves: Moves) -> None:
    """The prompt the mark names is not among the session's delivered prompts (withdrawn meanwhile): it is set as
    `redeliver_event_id` before routing, but the routing carries only delivered prompts, so the next session takes the
    undelivered ones only and continues no cut session."""
    task, session, _prompt = _cut_scene(moves)
    assert moves.run() == 1
    unknown = new_id()
    moves.desk.execute("UPDATE hub.session SET release_event_id = %s WHERE id = %s", unknown, session)
    follow = moves.prompt(task)
    moves.answer(session, "cutting")
    moves.end(session, cut=moves.mark(session).prompt_event_id)
    successor = moves.mains(task)[1][0]
    assert [p.event_id for p in moves.routed(task)[successor].pending] == [follow]
    assert moves.desk.rows("SELECT redeliver_event_id::text FROM hub.session WHERE id = %s", session) == [(unknown,)]
    assert moves.desk.rows("SELECT failover_of FROM hub.session WHERE id = %s", successor) == [(None,)]


def test_a_plain_cut_with_nothing_else_pending_creates_exactly_one_next_session(moves: Moves) -> None:
    """Only the cut prompt is carried: `carry_over` still creates the next session, on the target, after that prompt,
    triggered by its author, and it continues the cut session (ADR-631 section 3 step 4)."""
    task, session, prompt = _cut_scene(moves)
    assert moves.routed(task)[session].pending == ()
    assert moves.run() == 1
    moves.answer(session, "cutting")
    moves.end(session, cut=moves.mark(session).prompt_event_id)
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]
    successor = found[1][0]
    assert [p.event_id for p in moves.routed(task)[successor].pending] == [prompt]
    assert moves.desk.rows("SELECT triggered_by::text FROM hub.session WHERE id = %s", successor) == [
        (moves.desk.scene.writer.id,)
    ]
    row = moves.desk.session(successor)
    assert (row["failover_of"], row["cut"]) == (session, True)
    assert moves.desk.session(session)["cut"] is False


def test_a_late_cutting_and_its_end_after_the_timeout_repeat_the_prompt_exactly_once(moves: Moves) -> None:
    """Implementation item 3 (ADR-631 at 0d85c141): the device answers `cutting` only after the hub's timeout cleared
    the mark. The hub takes `cut` and `prompt_event_id` from the device's answer and end, not from its mark (here
    overwritten to prove it), so the next session repeats the cut prompt exactly once, before the prompt that came
    meanwhile, on the next device with room (no stored target any more), with `failover_of` and `cut`."""
    task, session, prompt = _cut_scene(moves)
    assert moves.run() == 1
    moves.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    moves.desk.online(moves.short, SHORT)
    moves.desk.online(moves.room, ROOM)
    moves.run()  # the timeout clears the mark; this round asks nothing more for the session
    assert not moves.mark(session).open
    moves.desk.execute("UPDATE hub.session SET release_event_id = %s WHERE id = %s", new_id(), session)
    follow = moves.prompt(task)
    assert moves.answer(session, "cutting", prompt=prompt)[0][1] == "ok"
    found = moves.mark(session)
    assert (found.outcome, found.cut, found.prompt_event_id, found.open) == ("cutting", True, prompt, False)
    moves.end(session, cut=prompt)
    mains = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in mains] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]
    successor = mains[1][0]
    assert [p.event_id for p in moves.routed(task)[successor].pending] == [prompt, follow]
    row = moves.desk.session(successor)
    assert (row["failover_of"], row["cut"]) == (session, True)
    assert moves.state(moves.room)["failovers"] == [
        {"session_id": successor, "from_session": session, "cancelled_runs": 0, "cut": True}
    ]
    assert [r[3]["cut"] for r in audit_rows(moves.desk, "task.moved")] == [True]


def test_the_end_alone_names_the_cut(moves: Moves) -> None:
    """The answer `cutting` was lost or arrives later: the `stopped`/`device_short` end of the cut session names `cut`
    and the prompt, and the next session repeats it all the same."""
    task, session, prompt = _cut_scene(moves)
    assert moves.run() == 1
    moves.end(session, cut=prompt)
    successor = moves.mains(task)[1][0]
    assert [p.event_id for p in moves.routed(task)[successor].pending] == [prompt]
    assert moves.desk.session(successor)["cut"] is True
    moves.answer(session, "cutting", prompt=prompt)  # the late answer changes nothing more
    assert len(moves.mains(task)) == 2


def test_the_next_attempt_of_a_refused_start_keeps_the_cut(moves: Moves) -> None:
    """The next session of a cut is refused for lack of capacity: the hub's attempt (`agent_hub.sessions.retry`) keeps
    `failover_of`, so it still repeats the cut turn (`cut` on the session row and the `failovers` entry)."""
    task, session, prompt = _cut_scene(moves)
    assert moves.run() == 1
    moves.answer(session, "cutting")
    moves.end(session, cut=moves.mark(session).prompt_event_id)
    successor = moves.mains(task)[1][0]
    moves.desk.transition(successor, "failed", "capacity_exhausted", device=moves.room)
    found = moves.mains(task)
    assert len(found) == 3
    attempt = found[2][0]
    row = moves.desk.session(attempt)
    assert (row["failover_of"], row["cut"]) == (session, True)
    if found[2][2] == moves.room.id:
        assert moves.state(moves.room)["failovers"][0]["cut"] is True
    assert [p.event_id for p in moves.routed(task)[attempt].pending] == [prompt]


def test_the_next_attempt_of_a_failed_start_keeps_the_cut(moves: Moves) -> None:
    """The next session of a cut fails its start for a reason the platform is responsible for, before it delivered
    anything: the platform's attempt (`agent_hub.sessions.recovery`) carries `failover_of` along, so it still repeats
    the cut turn."""
    task, session, prompt = _cut_scene(moves)
    assert moves.run() == 1
    moves.answer(session, "cutting")
    moves.end(session, cut=moves.mark(session).prompt_event_id)
    successor = moves.mains(task)[1][0]
    moves.desk.transition(successor, "failed", "vm_start_failed", device=moves.room)
    found = moves.mains(task)
    assert len(found) == 3
    row = moves.desk.session(found[2][0])
    assert (row["recovery_of"], row["failover_of"], row["cut"]) == (successor, session, True)
    assert [p.event_id for p in moves.routed(task)[found[2][0]].pending] == [prompt]


def test_the_hubs_check_is_a_pre_filter_and_the_device_refuses_the_cut(moves: Moves) -> None:
    """An operation of the turn registered before the hub recorded the turn's delivery (the transition reaches the hub
    late through the device's outbox) passes the hub's pre-filter; the device's own check refuses the cut (`busy`),
    and the task moves after its turn instead."""
    task, session = moves.task()
    moves.desk.hub.clock.advance(1)
    second = moves.prompt(task)
    moves.ops.decide(session, "github.comment")  # registered at once, before the outbox brings the transition
    moves.desk.hub.clock.advance(1)
    moves.desk.transition(session, "working")
    moves.ops.decide(session, "workvm.request")
    moves.make_short(task=task)
    assert moves.run() == 1
    assert moves.mark(session).prompt_event_id == second
    moves.answer(session, "busy")
    assert not moves.mark(session).open
    assert moves.desk.rows("SELECT move_after_turn IS NOT NULL FROM hub.task WHERE id = %s", task) == [(True,)]
    assert len(moves.mains(task)) == 1


# --- the cut of a waiting turn (section 6) ---


def _cut_scene(moves: Moves) -> tuple[str, str, str]:
    """A task whose turn waits for its work VM on `S`: its `workvm.request` is accepted and its start is queued; the
    prompt that started the turn."""
    task, session = moves.task(state="working")
    moves.desk.hub.clock.advance(1)
    moves.ops.decide(session, "workvm.request")
    moves.make_short(task=task)
    prompt = moves.routed(task)[session].delivered[-1].event_id
    return task, session, prompt


def test_a_waiting_turn_without_an_effect_is_cut_and_repeated_on_the_target(moves: Moves) -> None:
    """The mark names the prompt; the device lists it; after `cutting` and the end the next session on the target gets
    that prompt again, once, before the prompts that came meanwhile, and `task.moved` names the cut."""
    task, session, prompt = _cut_scene(moves)
    moves.desk.hub.clock.advance(1)
    moves.ops.decide(session, "github.get_issue")  # a read is no effect outside the platform
    assert moves.run() == 1
    found = moves.mark(session)
    assert (found.cut, found.prompt_event_id, found.target) == (True, prompt, moves.room.id)
    assert moves.state(moves.short)["sessions"][0]["release"] == {
        "reason": "device_short",
        "within_s": marks.RELEASE_TIMEOUT,
        "cut": True,
        "prompt_event_id": prompt,
        "requested_at": format_time(moves.desk.hub.clock()),
    }
    follow = moves.prompt(task)
    moves.answer(session, "cutting")
    moves.end(session, cut=moves.mark(session).prompt_event_id)
    successor = moves.mains(task)[1][0]
    assert moves.mains(task)[1][2] == moves.room.id
    taken = [p.event_id for p in moves.routed(task)[successor].pending]
    assert taken == [prompt, follow]
    assert [row[3]["cut"] for row in audit_rows(moves.desk, "task.moved")] == [True]
    # the next session continues the cut one: `failover_of` and the `failovers` entry with `cut`
    assert moves.desk.rows("SELECT failover_of::text FROM hub.session WHERE id = %s", successor) == [(session,)]
    listed = moves.state(moves.room)
    assert listed["failovers"] == [{"session_id": successor, "from_session": session, "cancelled_runs": 0, "cut": True}]
    assert listed["sessions"][0]["resume_from"] == session


def _follow_up_while_stopping(moves: Moves, task: str, session: str, cut: str | None) -> tuple[str, str]:
    """The device begins to end the released session (`stopping`/`device_short`, naming the cut), a follow-up arrives
    and the device ends the session: the follow-up and the next session (main sessions of the task checked on the
    way)."""
    extra = {} if cut is None else {"cut": True, "prompt_event_id": cut}
    seq = moves.outbox.position(moves.short) + 1
    moves.outbox.statuses(moves.outbox.transition(seq, session, "stopping", marks.REASON, **extra))
    with moves.desk.hub.pool.connection() as connection:
        assert marks.held(connection, [session]) == {session}
    follow = moves.prompt(task)
    assert [(row[0], row[1]) for row in moves.mains(task)] == [(session, "stopping")]
    assert follow not in moves.pending(moves.short)
    seq = moves.outbox.position(moves.short) + 1
    statuses = moves.outbox.statuses(moves.outbox.transition(seq, session, "stopped", marks.REASON, **extra))
    assert [status for _seq, status, _error in statuses] == ["ok"], statuses
    found = moves.mains(task)
    assert [(row[1], row[2], row[3]) for row in found] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]
    return follow, found[1][0]


def test_a_follow_up_while_a_cut_session_stops_still_repeats_the_cut(moves: Moves) -> None:
    """Review 1 of ebf0ca3: a follow-up while a cut session is `stopping` with `device_short` is held (the end creates
    the next session): it creates no session of its own, and the end's next session repeats the cut turn before it,
    continues the cut session and names the move."""
    task, session, prompt = _cut_scene(moves)
    assert moves.run() == 1
    assert moves.answer(session, "cutting")[0][1] == "ok"
    follow, successor = _follow_up_while_stopping(moves, task, session, prompt)
    assert [p.event_id for p in moves.routed(task)[successor].pending] == [prompt, follow]
    row = moves.desk.session(successor)
    assert (row["failover_of"], row["cut"]) == (session, True)
    assert [r[3] for r in audit_rows(moves.desk, "task.moved")] == [
        {"from_device": moves.short.id, "to_device": moves.room.id, "reason": "device_short", "cut": True}
    ]


def test_a_follow_up_while_a_released_session_stops_completes_the_move(moves: Moves) -> None:
    """The same for a plain release: the end's next session on the target takes the follow-up and names the move."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    assert moves.answer(session, "releasing")[0][1] == "ok"
    follow, successor = _follow_up_while_stopping(moves, task, session, None)
    assert [p.event_id for p in moves.routed(task)[successor].pending] == [follow]
    assert moves.desk.session(successor)["cut"] is False
    assert [r[3] for r in audit_rows(moves.desk, "task.moved")] == [
        {"from_device": moves.short.id, "to_device": moves.room.id, "reason": "device_short", "cut": False}
    ]


def release_history(moves: Moves, session: str) -> list[tuple[Any, ...]]:
    """`(seq, kind, requested_at, outcome, event_id, closed)` of the session's rows of `hub.session_release`."""
    return [
        tuple(row)
        for row in moves.desk.rows(
            "SELECT seq, kind, requested_at, outcome, event_id::text, closed_at IS NOT NULL FROM hub.session_release"
            " WHERE session_id = %s ORDER BY seq",
            session,
        )
    ]


def test_a_second_request_keeps_the_answer_to_the_first(moves: Moves) -> None:
    """KONZEPT E-66: the `release_*` columns hold only the newest request, so the next request of the session replaces
    the device's `busy` to the one before; the history keeps both requests, the answer and the clearing for good."""
    _task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    first = moves.mark(session).requested_at
    moves.answer(session, "busy")
    moves.desk.hub.clock.advance(marks.BUSY_WAIT.total_seconds())
    moves.desk.online(moves.room, ROOM)
    moves.make_short()
    assert moves.run() == 1
    second = moves.mark(session)
    assert (second.outcome, second.requested_at == first) == (None, False)
    assert release_history(moves, session) == [
        (1, "requested", first, None, None, False),
        (2, "answered", first, "busy", None, False),
        (3, "closed", first, "busy", None, True),
        (4, "requested", second.requested_at, None, None, False),
    ]


def test_the_history_keeps_the_cut_and_its_prompt(moves: Moves) -> None:
    """The answer `cutting` with the cut turn's prompt is kept with the request; the `stopping` and `stopped` that name
    the same prompt again add nothing, and the end clears the mark."""
    _task, session, prompt = _cut_scene(moves)
    assert moves.run() == 1
    requested = moves.mark(session).requested_at
    moves.answer(session, "cutting")
    moves.end(session, cut=prompt)
    assert release_history(moves, session) == [
        (1, "requested", requested, None, prompt, False),
        (2, "answered", requested, "cutting", prompt, False),
        (3, "closed", requested, "cutting", prompt, True),
    ]


def test_a_busy_after_the_timeout_is_kept_and_changes_nothing_more(moves: Moves, published: MemoryPublisher) -> None:
    """A `busy` to a cut that comes after `RELEASE_TIMEOUT` plus `DELIVERY_WINDOW` cleared the mark: the history keeps
    it after the clearing (`answered` `busy`, no second `closed`), and as the mark is no longer open it changes nothing
    more - no `move_after_turn`, no reconcile hint, the task row stays as it is."""
    task, session, prompt = _cut_scene(moves)
    assert moves.run() == 1
    requested = moves.mark(session).requested_at
    assert requested is not None
    moves.desk.online(moves.short, ROOM)  # no longer short: the next round only clears the overdue mark
    moves.desk.execute("DELETE FROM hub.device_vm_queue WHERE device_id = %s", moves.short.id)
    moves.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    assert moves.run() == 0
    assert not moves.mark(session).open
    before = moves.desk.rows("SELECT * FROM hub.task WHERE id = %s", task)
    published.clear()
    assert moves.answer(session, "busy", requested=format_time(requested))[0][1] == "ok"
    assert release_history(moves, session) == [
        (1, "requested", requested, None, prompt, False),
        (2, "closed", requested, None, prompt, True),
        (3, "answered", requested, "busy", prompt, True),
    ]
    assert moves.desk.rows("SELECT * FROM hub.task WHERE id = %s", task) == before
    assert moves.desk.rows("SELECT move_after_turn FROM hub.task WHERE id = %s", task) == [(None,)]
    assert reconciles(published, moves.short) == 0


def test_a_cut_does_not_wait_for_the_cooldown(moves: Moves) -> None:
    task, session, _prompt = _cut_scene(moves)
    moves.desk.execute("UPDATE hub.task SET moved_at = %s WHERE id = %s", moves.now(), task)
    assert moves.run() == 1
    assert moves.mark(session).cut


def test_the_round_asks_a_task_waiting_for_its_move_after_a_turn_without_the_cooldown(moves: Moves) -> None:
    """Between turns the job waits for the cooldown after a move, except for a task with `move_after_turn`: the end
    of that turn would have asked without it, and so does the round that finds the task between turns."""
    task, session = moves.task()
    moves.desk.execute("UPDATE hub.task SET moved_at = %s WHERE id = %s", moves.now(), task)
    moves.make_short()
    assert moves.run() == 0
    moves.desk.execute("UPDATE hub.task SET move_after_turn = %s WHERE id = %s", moves.now(), task)
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


def test_a_new_request_keeps_the_mark_and_the_move_after_turn_it_replaces(moves: Moves) -> None:
    """KONZEPT E-66 (20261210092540_row_history): a new request clears the task's `move_after_turn` and replaces the
    session's answered mark; `hub.row_history` keeps the values it replaced, while the readers see only the new mark."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    moves.answer(session, "busy")
    moves.desk.execute("UPDATE hub.task SET move_after_turn = %s WHERE id = %s", moves.now(), task)
    moves.desk.hub.clock.advance(20)
    moves.make_short()
    assert moves.run() == 1
    mark = moves.mark(session)
    assert (mark.open, mark.outcome) == (True, None)
    assert moves.desk.rows("SELECT move_after_turn FROM hub.task WHERE id = %s", task) == [(None,)]
    replaced = [
        values
        for (values,) in moves.desk.rows(
            "SELECT old_values FROM hub.row_history WHERE table_name = 'session' AND op = 'update'"
            " AND row_key ->> 'id' = %s AND old_values ? 'release_outcome' ORDER BY changed_at, id",
            str(session),
        )
    ]
    assert any(v["release_outcome"] == "busy" and v["release_closed_at"] is not None for v in replaced), replaced
    kept = moves.desk.rows(
        "SELECT old_values ->> 'move_after_turn' IS NULL, sel_kind, sel_id::text FROM hub.row_history"
        " WHERE table_name = 'task' AND op = 'update' AND row_key ->> 'id' = %s ORDER BY changed_at, id",
        str(task),
    )
    # the first row is the test's own setting of the mark (it replaced NULL), the second the request's clearing
    assert kept == [(True, "task", str(task)), (False, "task", str(task))]


def test_the_bound_per_round_counts_the_marks_of_every_hub_process(moves: Moves) -> None:
    """`REBALANCE_PER_ROUND` counts the marks requested for the short device within the last `INTERVAL_SECONDS`
    under the audit lock: a second process's round right after the first asks nothing more; the next round asks
    the third task."""
    sessions = []
    for _index in range(3):
        sessions.append(moves.task()[1])
        moves.desk.hub.clock.advance(1)
    moves.make_short()
    assert moves.run() == rebalance.REBALANCE_PER_ROUND
    moves.desk.hub.clock.advance(1)
    moves.desk.online(moves.room, ROOM)
    moves.make_short()
    assert moves.run() == 0  # another hub process in the same round
    with moves.desk.hub.pool.connection() as connection:
        assert rebalance.requested_lately(connection, moves.short.id, moves.now()) == rebalance.REBALANCE_PER_ROUND
    moves.desk.hub.clock.advance(rebalance.INTERVAL_SECONDS)
    moves.desk.online(moves.room, ROOM)
    moves.make_short()
    assert moves.run() == 1
    assert all(moves.mark(session).open for session in sessions)


def test_sessions_that_keep_answering_busy_do_not_take_every_round(moves: Moves) -> None:
    """Review 2 of #672 (L-1): `busy` between turns sets no cooldown and does not change a session's newest transition,
    so with "longest unused first" alone the two longest unused tasks took both releases of every round and no other
    task of the device was ever asked. The job asks in turn (`rebalance.candidates`): never asked first, then asked
    longest ago, then longest unused - two rounds ask every task, the third asks none (`marks.BUSY_WAIT`), and once
    the first answer is that old the first two are asked again."""
    sessions = []
    for _index in range(4):
        sessions.append(moves.task()[1])
        moves.desk.hub.clock.advance(1)
    asked: list[list[str]] = []
    for expected in (2, 2, 0, 2):
        if len(asked) == 3:
            moves.desk.hub.clock.advance(marks.BUSY_WAIT.total_seconds() - 3 * rebalance.INTERVAL_SECONDS)
        moves.desk.online(moves.room, ROOM)
        moves.make_short()
        assert moves.run() == expected
        asked.append([session for session in sessions if moves.mark(session).open])
        for session in asked[-1]:
            moves.answer(session, "busy")
        moves.desk.hub.clock.advance(rebalance.INTERVAL_SECONDS)
    assert asked == [sessions[:2], sessions[2:], [], sessions[:2]]


def test_a_follow_up_after_the_cooldown_goes_through_the_scheduler_without_a_move(moves: Moves) -> None:
    """ADR-631 section 4 with a time limit: the end of a released session that created no next session stays a
    pending move for one `MOVE_COOLDOWN`; a later follow-up is placed by the scheduler as today and writes no
    `task.moved` (only the end's row to the stored target exists)."""
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    moves.answer(session, "releasing")
    moves.end(session)
    rows_before = audit_rows(moves.desk, "task.moved")
    moves.desk.hub.clock.advance(int(marks.MOVE_COOLDOWN.total_seconds()) + 1)
    moves.desk.online(moves.short, ROOM)
    moves.desk.online(moves.room, ROOM)
    with moves.desk.hub.pool.connection() as connection:
        assert prompts.pending_move(connection, session, moves.now()) is None
    moves.prompt(task)
    successor = moves.mains(task)[1]
    assert successor[3] is None  # no `moved_from`: not a move
    assert audit_rows(moves.desk, "task.moved") == rows_before


def test_a_next_session_between_turns_is_no_failover(moves: Moves) -> None:
    task, session = moves.task()
    moves.make_short()
    moves.prompt(task)
    moves.answer(session, "releasing")
    moves.end(session)
    successor = moves.mains(task)[1][0]
    assert moves.desk.rows("SELECT failover_of FROM hub.session WHERE id = %s", successor) == [(None,)]
    assert moves.state(moves.room)["failovers"] == []
    # a session continued as after a failed device (`failover_of` without a cut) is listed without `cut`
    moves.desk.execute("UPDATE hub.session SET failover_of = %s WHERE id = %s", session, successor)
    assert moves.state(moves.room)["failovers"] == [
        {"session_id": successor, "from_session": session, "cancelled_runs": 0}
    ]


@pytest.mark.parametrize("op_class", sorted(CLASS_TYPES))
def test_a_cut_is_never_requested_after_an_operation_of_a_class_but_read(moves: Moves, op_class: str) -> None:
    """One test per class: the turn goes on and the task gets `move_after_turn`."""
    task, session, _prompt = _cut_scene(moves)
    moves.desk.hub.clock.advance(1)
    if op_class == "ask":  # the hub refuses a new question (ADR-2911); one an earlier hub accepted still counts
        moves.ops.asked(session, CLASS_TYPES[op_class])
    else:
        moves.ops.decide(session, CLASS_TYPES[op_class])
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    assert moves.desk.rows("SELECT move_after_turn IS NOT NULL FROM hub.task WHERE id = %s", task) == [(True,)]


@pytest.mark.parametrize(
    ("state", "cut"),
    [
        ("received", False),
        ("accepted", False),
        ("duplicate", False),
        ("executing", False),
        ("succeeded", False),
        ("failed", False),
        ("expired", False),
        ("rejected", True),
        ("denied", True),
    ],
)
def test_the_bound_counts_an_operation_in_any_state_but_rejected_and_denied(
    moves: Moves, state: str, cut: bool
) -> None:
    _task, session, _prompt = _cut_scene(moves)
    moves.desk.hub.clock.advance(1)
    operation, _answer = moves.ops.decide(session, "github.comment")
    moves.desk.execute(
        "UPDATE hub.operation SET state = %s, duplicate_of = CASE WHEN %s = 'duplicate' THEN id END WHERE id = %s",
        state,
        state,
        operation,
    )
    assert moves.run() == int(cut)


def test_an_operation_before_the_turn_began_does_not_count(moves: Moves) -> None:
    """A comment of the previous turn is no effect of the waiting turn; the cut repeats the prompt of this turn."""
    task, session = moves.task(state="working")
    moves.desk.hub.clock.advance(1)
    moves.ops.decide(session, "github.comment")
    moves.desk.transition(session, "idle")
    moves.desk.hub.clock.advance(1)
    second = moves.prompt(task)
    moves.desk.transition(session, "working")  # the next turn, started by the second prompt
    moves.desk.hub.clock.advance(1)
    moves.ops.decide(session, "workvm.request")
    moves.make_short(task=task)
    assert moves.run() == 1
    assert moves.mark(session).prompt_event_id == second


@pytest.mark.parametrize("reason", [prompts.PLATFORM_TURN, prompts.TYPED_TURN])
def test_a_turn_no_queue_prompt_started_is_not_cut(moves: Moves, reason: str) -> None:
    task, session = moves.task()
    moves.desk.hub.clock.advance(1)
    moves.desk.transition(session, "working", reason)
    moves.desk.hub.clock.advance(1)
    moves.ops.decide(session, "workvm.request")
    moves.make_short(task=task)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None


@pytest.mark.parametrize("since", [None, timedelta(days=1), -timedelta(days=1)], ids=["no_row", "by_number", "by_time"])
def test_a_counted_step_that_delivered_no_prompt_is_not_cut(moves: Moves, since: timedelta | None) -> None:
    """The newest `working` step took no prompt (none waited): the newest delivered prompt is the one of the earlier,
    finished turn, so the hub asks no cut naming it; the task moves after its turn. `since`: when the hub began to
    match steps by time, from now (`hub.prompt_steps_by_time`; None: no row, every step counted by number)."""
    if since is None:
        moves.desk.execute("DELETE FROM hub.prompt_steps_by_time")
    else:
        moves.desk.execute("UPDATE hub.prompt_steps_by_time SET since = %s", moves.now() + since)
    task, session = moves.task(state="working")
    first = moves.routed(task)[session].delivered[-1].event_id
    moves.desk.hub.clock.advance(1)
    moves.desk.transition(session, "idle")
    moves.desk.hub.clock.advance(1)
    moves.desk.transition(session, "working")  # a counted step with no prompt waiting
    moves.desk.hub.clock.advance(1)
    moves.ops.decide(session, "workvm.request")
    moves.make_short(task=task)
    assert [prompt.event_id for prompt in moves.routed(task)[session].delivered] == [first]
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    moves.desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE session_id = %s", session)
    moves.idle(session)
    found = moves.mark(session)
    assert (found.open, found.cut, found.prompt_event_id, found.target) == (True, False, None, moves.room.id)


def test_a_turn_is_not_cut_while_another_session_of_the_task_works(moves: Moves) -> None:
    task, session, _prompt = _cut_scene(moves)
    moves.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'working', %s)",
        new_id(),
        task,
        moves.desk.org,
        moves.desk.wg,
        moves.desk.scene.writer.id,
        moves.short.id,
        session,
        moves.now(),
    )
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None


def test_a_turn_that_cannot_be_cut_moves_right_after_its_end_without_cooldown(moves: Moves) -> None:
    task, session, _prompt = _cut_scene(moves)
    moves.desk.hub.clock.advance(1)
    moves.ops.decide(session, "github.comment")
    assert moves.run() == 0
    # a move a few minutes ago: the job would wait, the end of the turn does not
    moves.desk.execute("UPDATE hub.task SET moved_at = %s WHERE id = %s", moves.now(), task)
    moves.desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE session_id = %s", session)
    moves.idle(session)
    found = moves.mark(session)
    assert (found.open, found.cut, found.target) == (True, False, moves.room.id)
    assert moves.desk.rows("SELECT move_after_turn FROM hub.task WHERE id = %s", task) == [(None,)]


def test_the_mark_after_the_turn_is_dropped_when_the_device_has_room_again(moves: Moves) -> None:
    task, session, _prompt = _cut_scene(moves)
    moves.desk.hub.clock.advance(1)
    moves.ops.decide(session, "github.comment")
    assert moves.run() == 0
    moves.desk.online(moves.short, ROOM)
    moves.idle(session)
    assert moves.mark(session).requested_at is None
    assert moves.desk.rows("SELECT move_after_turn FROM hub.task WHERE id = %s", task) == [(None,)]


def test_busy_to_a_cut_moves_the_task_after_its_turn(moves: Moves) -> None:
    task, session, _prompt = _cut_scene(moves)
    assert moves.run() == 1
    moves.answer(session, "busy")
    assert moves.desk.rows("SELECT move_after_turn IS NOT NULL FROM hub.task WHERE id = %s", task) == [(True,)]
    moves.desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE session_id = %s", session)
    moves.idle(session)
    assert moves.mark(session).open


# --- the four-device simulation and the bookings (sections 1 and 4) ---


def test_four_devices_the_second_candidate_takes_a_task_when_the_best_one_is_booked(moves: Moves) -> None:
    """`S` short with three idle tasks; `B` has the lowest load score among the devices with room and has room for one
    task (6 GiB each), `C` has room for two, `D` has no RAM for a session VM, so its still lower score counts
    for nothing. Round one: the longest unused task books `B`, the second goes to `C` (`B` is booked), the third
    waits for the next round (two per device and round); round two asks for it on `C`, where one task is booked
    already."""
    second = moves.device()
    full = moves.device()
    tasks = []
    for _index in range(3):
        tasks.append(moves.task(away=(second, full)))
        moves.workvm(tasks[-1][1], mib=2048)
        moves.desk.hub.clock.advance(1)

    def report() -> None:
        moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 9000}, load=(20, 10))
        moves.desk.online(second, {**ROOM, "memory_free_mib": 13000}, load=(30, 40))
        moves.desk.online(full, {**ROOM, "memory_free_mib": 4000}, load=(5, 5))
        moves.make_short()

    report()
    assert moves.run() == 2
    targets = [moves.mark(session).target for _task, session in tasks]
    assert targets == [moves.room.id, second.id, None]
    moves.desk.hub.clock.advance(rebalance.INTERVAL_SECONDS)  # the next round
    report()
    assert moves.run() == 1
    assert moves.mark(tasks[2][1]).target == second.id


def _need(moves: Moves, task: str) -> int:
    """`need_mib` of the task; the batched read of the needs (`room.need_many`) gives the same in every scene."""
    with moves.desk.hub.pool.connection() as connection:
        need = room.need_mib(connection, task, moves.now())
        assert room.need_many(connection, [task], moves.now()) == {str(task): need}
        return need


def _booked(moves: Moves, device: Actor, without: str | None = None) -> int:
    with moves.desk.hub.pool.connection() as connection:
        return room.booked_mib(connection, device.id, moves.now(), without=without)


def _sample(moves: Moves, session: str, mib: int, ts: Any) -> None:
    """The only sample of a work VM of the session that `S` took at `ts` while it ran."""
    moves.desk.execute(
        "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, mem_limit_bytes, reachable,"
        " state) VALUES ('workvm', %s, %s, %s, %s, %s, true, 'running')",
        "wvm-" + new_id().replace("-", "")[-8:],
        ts,
        moves.short.id,
        session,
        mib * MIB,
    )


def test_a_torn_down_work_vm_counts_nothing_and_a_fresh_one_counts(moves: Moves) -> None:
    """`need_mib` counts a work VM only by a sample younger than `FRESH_SAMPLE`: a VM torn down while running
    (released, stopped for idleness, a test run's VM) keeps its last `running` sample, which then counts nothing and
    keeps the task off no device; a fresh VM counts, and so does a start of the task waiting in a VM start queue."""
    task, session = moves.task()  # a work VM of 4096 MiB sampled now
    _sample(moves, session, 2048, moves.now() - room.FRESH_SAMPLE + timedelta(seconds=1))
    _sample(moves, session, 8192, moves.now() - room.FRESH_SAMPLE)
    _sample(moves, session, 8192, moves.now() - timedelta(hours=6))
    assert _need(moves, task) == 4096 + 2048
    moves.queue(moves.short, task)
    assert _need(moves, task) == 4096 + 2048 + 4096
    moves.make_short()  # the queue now holds another task's start
    assert _need(moves, task) == 4096 + 2048
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 9000})  # room for the fresh VMs, none for the old ones
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


def test_a_ci_vm_sampled_by_another_device_counts_nothing(moves: Moves) -> None:
    """A CI VM of the task's pull request that a CI controller's device samples carries the task's session
    (`session_of_workvm`) but never moves with the task: `need_mib` counts only samples of the session's own device, so
    the CI VM neither adds to the need nor counts twice when its device is the candidate."""
    task, session = moves.task()
    moves.workvm(session, moves.room, mib=8192)  # a CI VM on `B`, sampled now
    assert _need(moves, task) == 4096
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 9000})
    moves.make_short()
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


def test_a_released_session_books_its_work_vms_until_the_next_session_has_one(moves: Moves) -> None:
    """The booked case (ADR-631 section 1): the next session a move created on `B` waits for its VM, maybe longer than
    `FRESH_SAMPLE`; its task books the need stored at the release request (`release_need_mib`: the work VMs the
    released session held then), however long ago, and neither a VM torn down before the request nor the teardown
    samples after it change that. Once the next session has a VM the booking and the released session's VMs count
    nothing."""
    task, session = moves.task()  # a work VM of 4096 MiB sampled now
    moves.desk.hub.clock.advance(1)
    _sample(moves, session, 2048, moves.now() - room.FRESH_SAMPLE - timedelta(seconds=1))  # torn down before
    moves.make_short()
    moves.prompt(task)
    assert moves.mark(session).target == moves.room.id
    assert _booked(moves, moves.room) == 4096  # the open mark
    moves.answer(session, "releasing")
    moves.desk.hub.clock.advance(5)
    moves.desk.execute(  # the device tears the work VMs down: their newest samples are `deleting`
        "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, mem_limit_bytes, reachable,"
        " state) SELECT DISTINCT ON (entity_id) entity_kind, entity_id, %s, device_id, session_id, mem_limit_bytes,"
        " true, 'deleting' FROM hub.metric_sample WHERE session_id = %s AND entity_kind = 'workvm'"
        " ORDER BY entity_id, ts DESC",
        moves.now(),
        session,
    )
    moves.end(session)
    successor = moves.mains(task)[1][0]
    assert moves.mains(task)[1][1:] == ("requested", moves.room.id, session)
    moves.desk.hub.clock.advance(int(room.FRESH_SAMPLE.total_seconds()) * 8)  # two hours without a VM
    assert _need(moves, task) == 4096
    assert _booked(moves, moves.room) == 4096
    assert _booked(moves, moves.room, without=task) == 0
    vm = moves.desk.vm(moves.room, "running")
    moves.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, successor)
    assert _need(moves, task) == 0
    assert _booked(moves, moves.room) == 0


def test_a_stale_queue_of_an_offline_device_books_nothing(moves: Moves) -> None:
    """An old VM-QUEUE row of a device that went offline still names a start of the task: `need_mib` counts only
    fresh queues (`monitoring.vm_queue.queues`, `stale`), so the row does not keep the task off `B`, which has room
    for its work VMs alone."""
    task, session = moves.task()
    moves.workvm(session, mib=2048)
    gone = moves.device()
    moves.desk.offline(gone)
    moves.queue(gone, task, ts=moves.now() - timedelta(hours=6))
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 9000})
    moves.make_short()
    with moves.desk.hub.pool.connection() as connection:
        assert room.need_mib(connection, task, moves.now()) == 4096 + 2048
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


def test_the_needs_of_several_tasks_are_read_at_once(moves: Moves) -> None:
    """ADR-1191: `room.need_many` gives every task exactly what `need_mib` gives it - its work VMs, its starts in a
    fresh queue but not in a stale one, the need a move booked for it, nothing for a task without any - in statements
    whose number does not grow with the number of tasks; no task sends no statement."""
    first, _first_session = moves.task()  # each task: a work VM of 4096 MiB sampled now on `S`
    second, _second_session = moves.task()
    third, third_session = moves.task()
    nothing = new_id()
    now = moves.now()
    since = format_time(now)
    start = {"kind": "work", "memory_mib": 2048, "cpus": 1, "since": since, "reason": "memory", "hold": False}
    moves.desk.execute(  # `S` holds two starts of the first task and one of the second
        "INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (device_id) DO UPDATE SET ts = EXCLUDED.ts, counts = EXCLUDED.counts, entries = EXCLUDED.entries",
        moves.short.id,
        now,
        Jsonb({"session": 0, "work": 3, "ci": 0}),
        Jsonb([{**start, "task_id": first}, {**start, "task_id": second}, {**start, "task_id": first}]),
    )
    gone = moves.device()
    moves.desk.offline(gone)
    moves.queue(gone, second, ts=now - timedelta(hours=6))  # a stale queue: it counts nothing
    moves.desk.execute(  # an open release mark books the need stored at the request
        "UPDATE hub.session SET release_target = %s, release_requested_at = %s, release_cut = false,"
        " release_need_mib = %s WHERE id = %s",
        moves.room.id,
        now,
        9000,
        third_session,
    )
    tasks = [first, second, third, nothing]

    def sent(wanted: list[str]) -> tuple[list[str], dict[str, int]]:
        found: list[str] = []
        with moves.desk.hub.pool.connection() as connection:
            execute = connection.execute

            def counted(query: Any, *args: Any, **kwargs: Any) -> Any:
                found.append(str(query))
                return execute(query, *args, **kwargs)

            connection.execute = counted
            try:
                return found, room.need_many(connection, wanted, now)
            finally:
                del connection.execute

    with moves.desk.hub.pool.connection() as connection:
        each = {str(task): room.need_mib(connection, task, now) for task in tasks}
    assert each == {str(first): 4096 + 2 * 2048, str(second): 4096 + 2048, str(third): 9000, str(nothing): 0}
    one, alone = sent([first])
    alls, many = sent(tasks)
    assert (alone, many) == ({str(first): each[str(first)]}, each)
    assert len(one) == len(alls) == 4, alls  # work VMs, booked needs, the queues that hold a start, those queues
    assert sent([]) == ([], {})


_RELEASED = """
INSERT INTO hub.session (<columns>)
SELECT <values> FROM hub.session x, generate_series(1, %(count)s) i WHERE x.id = ANY(%(sessions)s::uuid[])
"""
"""`count` ended copies of each of `sessions`, each released by a move whose mark was cleared (`_RELEASED_VALUES`)."""
_RELEASED_VALUES = {
    "id": V7,
    "state": "'stopped'",
    "ended_at": "x.created_at",
    "release_requested_at": "x.created_at",
    "release_closed_at": "x.created_at",
    "release_target": "x.device_id",
    "release_cut": "false",
    "release_event_id": "NULL",
    "release_outcome": "'releasing'",
    "release_need_mib": "64000",
}
_NEXT = """
INSERT INTO hub.session (<columns>)
SELECT <values> FROM hub.session x WHERE x.task_id = ANY(%(tasks)s::uuid[]) AND x.release_closed_at IS NOT NULL
"""
"""The next session a move created of each released copy (`_RELEASED`), ended without a VM (`_NEXT_VALUES`)."""
_NEXT_VALUES = {
    "id": V7,
    "state": "'stopped'",
    "ended_at": "x.created_at",
    "vm_id": "NULL",
    "moved_from": "x.id",
    "release_requested_at": "NULL",
    "release_closed_at": "NULL",
    "release_target": "NULL",
    "release_cut": "NULL",
    "release_event_id": "NULL",
    "release_outcome": "NULL",
    "release_need_mib": "NULL",
}
HISTORY = 40
"""The ended sessions released by a move of each task in `_history`, each with its ended next session."""
ELSEWHERE = 20 * HISTORY
"""The ended sessions released by a move and the live copies with an open mark of the task no read asks for
(`_elsewhere`). After `_history` the three asked tasks hold `3 * 2 * HISTORY` ended rows of `hub.session`; with only
`HISTORY` rows of each kind elsewhere the planner may rate a scan of every live session (`session_live`) or of every
moved session (`session_moved_from`) cheaper than `session_task_live`. Production holds far more live and moved
sessions of other tasks than sessions of the few tasks a move asks for, so the scene does as well."""
_OPEN = """
INSERT INTO hub.session (<columns>)
SELECT <values> FROM hub.session x, generate_series(1, %(count)s) i WHERE x.id = %(session)s
"""
"""`count` copies of a live session that have not ended, each with an open release mark (`_OPEN_VALUES`)."""
_OPEN_VALUES = {
    "id": V7,
    "release_requested_at": "x.created_at",
    "release_closed_at": "NULL",
    "release_target": "x.device_id",
    "release_cut": "false",
    "release_event_id": "NULL",
    "release_outcome": "NULL",
    "release_need_mib": "1",
}
_SAMPLES = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, mem_limit_bytes, reachable, state)
SELECT 'workvm', 'wvm-' || substr(md5(c.id::text), 1, 8), %(now)s, c.device_id, c.id, 4294967296, true, 'running'
FROM hub.session c WHERE c.task_id = %(task)s AND c.id <> %(session)s AND c.state NOT IN ('stopped', 'failed')
"""
"""A fresh work VM sample of each live copy of `_OPEN`."""


def _examined(moves: Moves, statement: str, params: Any, table: str) -> tuple[set[str], int]:
    """How `statement` reads `hub.<table>` (`EXPLAIN ANALYZE`): the indexes its scans read and the rows of the table
    they examine - returned, or removed again by a filter or a recheck, over all loops (as
    `tests/platform/hub/sessions/test_routing_indexes.py` reads a plan). The plan is the one of a table of production's
    size: the scan of a whole table and the plain index scan, which reads an index from end to end when no condition
    of the statement fits it, are switched off, as the planner takes them only for a test's small tables; so is a
    parallel plan, whose rows per loop are averages. `SET LOCAL` ends with the transaction, so the pool's connection
    goes back with its own settings."""
    with moves.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        connection.execute("SET LOCAL enable_indexscan = off")
        connection.execute("SET LOCAL max_parallel_workers_per_gather = 0")
        row = connection.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement, params).fetchone()
    assert row is not None
    plan = dict(row[0][0]["Plan"])
    scans = [node for node in _nodes(plan) if node.get("Relation Name") == table]
    indexes: set[str] = set()
    for scan in scans:
        indexes |= _own_indexes(scan)
    returned = sum(int(scan["Actual Rows"]) * int(scan["Actual Loops"]) for scan in scans)
    return indexes, returned + _reads(plan, table)[1]


def _needs_read(moves: Moves, tasks: list[str]) -> tuple[dict[str, int], list[tuple[set[str], int]]]:
    """`room.need_many` of the tasks, and what its statements `NEED_VMS`, `NEED_BOOKED` (on `hub.session`) and
    `NEED_QUEUES` (on `hub.device_vm_queue`) examine with the parameters it sent (`_examined`)."""
    sent: list[tuple[str, Any]] = []
    with moves.desk.hub.pool.connection() as connection:
        execute = connection.execute

        def kept(query: Any, params: Any = None, **kwargs: Any) -> Any:
            sent.append((str(query), params))
            return execute(query, params, **kwargs)

        connection.execute = kept
        try:
            needs = room.need_many(connection, tasks, moves.now())
        finally:
            del connection.execute
    params = dict(sent)
    read = [
        _examined(moves, room.NEED_VMS, params[room.NEED_VMS], "session"),
        _examined(moves, room.NEED_BOOKED, params[room.NEED_BOOKED], "session"),
        _examined(moves, room.NEED_QUEUES, params[room.NEED_QUEUES], "device_vm_queue"),
    ]
    return needs, read


def _history(
    moves: Moves, owner: psycopg.Connection[Any], sessions: list[str], tasks: list[str], count: int = HISTORY
) -> None:
    """`count` ended sessions of each task released by a move whose mark was cleared, each with its ended next
    session without a VM, and fresh queues of three more devices that hold starts of other tasks."""
    released = _copied(owner, _RELEASED, "session", _RELEASED_VALUES)
    following = _copied(owner, _NEXT, "session", _NEXT_VALUES)
    with owner.transaction():
        owner.execute(released, {"count": count, "sessions": sessions})
        owner.execute(following, {"tasks": tasks})
    for _ in range(3):
        moves.queue(moves.device())
    with owner.transaction():
        owner.execute("ANALYZE hub.session, hub.device_vm_queue")


def _elsewhere(moves: Moves, owner: psycopg.Connection[Any]) -> None:
    """Another task, which no read of the test asks for, as production holds many: its `_history` of `ELSEWHERE`
    sessions, and `ELSEWHERE` live copies of its session with an open mark and a fresh work VM each. Every index that
    holds rows of every task and whose partial predicate the statements of `need_many` imply - `session_live`,
    `session_release_open`, `session_moved_from` and `metric_sample_workvm` read from end to end - then holds at least
    `ELSEWHERE` rows no asked task has, while the conditions on the asked tasks find their few rows in
    `session_task_live` and `session_release_open_task`; so the planner's choice does not turn on an index that is still
    empty or on a table the asked tasks' history fills."""
    task, session = moves.task()
    _history(moves, owner, [session], [task], ELSEWHERE)
    opened = _copied(owner, _OPEN, "session", _OPEN_VALUES)
    with owner.transaction():
        owner.execute(opened, {"count": ELSEWHERE, "session": session})
        owner.execute(_SAMPLES, {"now": moves.now(), "task": task, "session": session})
    with owner.transaction():
        owner.execute("ANALYZE hub.session, hub.metric_sample, hub.device_vm_queue")


def test_the_batched_needs_read_no_ended_session_and_no_queue_of_another_task(
    moves: Moves, owner: psycopg.Connection[Any]
) -> None:
    """Review 2 of #2046 at 47a5b110, defect 2 (ADR-1191): `room.need_many` reads a task's live sessions through
    `session_task_live` (`NEED_VMS`, and the next sessions of `NEED_BOOKED`), its open marks through
    `session_release_open_task` and the queues that hold a start of it through the GIN index `device_vm_queue_task`
    (`NEED_QUEUES`). With `HISTORY` ended sessions per task released by a move whose mark was cleared, each with an
    ended next session, and the fresh queues of three more devices holding starts of other tasks, every statement
    examines exactly the rows it examined before, and every task's need is the same. Review 1 pass 16 at 5f93641e:
    each statement reads exactly these indexes on `hub.session` (and the primary key for the released sessions), never
    one that holds the rows of every task (`_elsewhere`)."""
    first, first_session = moves.task()  # each task: a work VM of 4096 MiB sampled now on `S`
    second, second_session = moves.task()
    third, third_session = moves.task()
    moves.queue(moves.short, first)  # `S` holds a start of 4096 MiB of the first task
    moves.desk.execute(  # an open release mark books the need stored at the request
        "UPDATE hub.session SET release_target = %s, release_requested_at = %s, release_cut = false,"
        " release_need_mib = %s WHERE id = %s",
        moves.room.id,
        moves.now(),
        9000,
        third_session,
    )
    tasks = [first, second, third]
    _elsewhere(moves, owner)  # after the three tasks started, so their starts never see the live copies on `S`
    needs, before = _needs_read(moves, tasks)
    assert needs == {first: 4096 + 4096, second: 4096, third: 9000}
    assert before[0][0] == {"session_task_live"}, before  # NEED_VMS: the live sessions of the asked tasks
    booked = before[1][0] - {"session_pkey"}  # NEED_BOOKED: the released sessions by primary key
    assert booked == {"session_task_live", "session_release_open_task"}, before  # never session_release_open
    assert before[2][0] == {"device_vm_queue_task"}, before  # no queue is expanded without it
    _history(moves, owner, [first_session, second_session, third_session], tasks)
    ended = moves.desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s AND state = 'stopped'", first)
    assert int(ended[0][0]) >= 2 * HISTORY
    assert _needs_read(moves, tasks) == (needs, before)


def test_two_hub_processes_never_book_the_same_room(moves: Moves) -> None:
    """Both compute the room before the lock and see `B` free; the second one re-reads the bookings under the audit
    lock and finds no room any more (6 GiB each)."""
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 9000})
    first, first_session = moves.task()
    moves.workvm(first_session, mib=2048)
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 9000})
    second, second_session = moves.task()
    moves.workvm(second_session, mib=2048)
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 9000})
    moves.make_short()
    plans = []
    for task in (first, second):
        with moves.desk.hub.pool.connection() as connection:
            device = room.device(connection, moves.short.id, moves.now())
            row = connection.execute(
                "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s", (task,)
            ).fetchone()
            plans.append(room.plan(connection, TaskRow(*row), device, moves.now(), 30))
    assert all(plan.candidates for plan in plans)
    for plan, session, task in ((plans[0], first_session, first), (plans[1], second_session, second)):
        with transaction(moves.desk.hub.pool) as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            target = room.pick(connection, plan, moves.now())
            if target is not None:
                marks.request(
                    connection,
                    target.device_id,
                    moves.now(),
                    Effects(),
                    session_id=session,
                    device_id=moves.short.id,
                    task_id=task,
                    need_mib=plan.need_mib,
                )
    assert (moves.mark(first_session).target, moves.mark(second_session).requested_at) == (moves.room.id, None)


def test_the_room_is_computed_before_the_audit_lock_on_every_path(
    moves: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-631 section 1: the job, the prompt, the end of a released session (its next session, `prompts.move_plan`
    in the outbox handler) and the follow-up after an end without a next session (`prompts.task_move_plan` in
    `add_prompt`) compute the room (`room.plan`) without the audit lock."""
    seen: list[bool] = []
    original = room.plan

    def spy(connection: Any, *args: Any, **kwargs: Any) -> Any:
        held = connection.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
            " AND objid = %s)",
            (AUDIT_LOCK,),
        ).fetchone()
        seen.append(bool(held[0]))
        return original(connection, *args, **kwargs)

    monkeypatch.setattr(room, "plan", spy)
    task, session = moves.task()
    moves.make_short()
    assert moves.run() == 1
    other, other_session = moves.task()
    moves.make_short()
    moves.prompt(other)
    assert moves.mark(other_session).open
    before = len(seen)
    # the end of the prompted one creates its next session on `B` with the room computed before the locks
    moves.answer(other_session, "releasing")
    moves.end(other_session)
    assert moves.mains(other)[1][2] == moves.room.id
    assert len(seen) > before
    # the first one ends without a waiting prompt: its follow-up places the new main session on the stored target
    moves.answer(session, "releasing")
    moves.end(session)
    before = len(seen)
    moves.prompt(task)
    assert moves.mains(task)[1][2:] == (moves.room.id, session)
    assert len(seen) > before
    assert not any(seen)


def test_an_end_without_a_prepared_room_computes_it_and_a_bad_item_prepares_nothing(moves: Moves) -> None:
    """A caller that applies the end of a released session without a room computed before (a hub-internal transition)
    still places the next session on the target (`prompts.moved_to` computes it); a push whose transition names no
    valid session prepares nothing (its handler refuses it as before)."""
    task, session = moves.task()
    moves.make_short()
    follow = moves.prompt(task)
    moves.answer(session, "releasing")
    moves.desk.transition(session, "stopping", marks.REASON)
    moves.desk.transition(session, "stopped", marks.REASON)
    found = moves.mains(task)
    assert found[1][2:] == (moves.room.id, session)
    assert [p.event_id for p in moves.routed(task)[found[1][0]].pending] == [follow]
    with transaction(moves.desk.hub.pool) as connection:
        push = PushContext(connection, UUID(moves.short.id), moves.now(), b"")
        raw = RawItem(origin_seq=1, item_kind="session_transition", body={"session_id": "no-uuid", "state": "stopped"})
        handlers_session.prepare(push, [raw])
        assert push.rooms == {}


def _remote_child(moves: Moves, task: str, parent: str, state: str) -> str:
    """A child of the task placed on `B` (another device than its main session's), in `state`."""
    child = new_id()
    moves.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s)",
        child,
        task,
        moves.desk.org,
        moves.desk.wg,
        moves.desk.scene.writer.id,
        moves.room.id,
        parent,
        state,
        moves.now(),
    )
    return child


@pytest.mark.parametrize("state", ["requested", "prompt_delivering"])
def test_a_child_on_another_device_that_works_keeps_the_task_from_a_release_and_a_cut(moves: Moves, state: str) -> None:
    """The main device cannot see that child's turn (ADR-631 section 2): a child elsewhere in a state other than
    `idle`, `suspended` or final keeps the task between turns and its waiting turn from a cut; an idle one does not."""
    task, session = moves.task()
    child = _remote_child(moves, task, session, state)
    moves.make_short()
    assert moves.run() == 0
    with moves.desk.hub.pool.connection() as connection:
        assert marks.busy(connection, task) == "remote_child"
        assert marks.remote_child_reported_busy(connection, task) is True  # step 4 sees the same child by its state
    moves.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", child)
    with moves.desk.hub.pool.connection() as connection:
        assert marks.remote_child_reported_busy(connection, task) is False  # idle, no instruction, no job
    assert moves.run() == 1
    cut_task, cut_session, _prompt = _cut_scene(moves)
    other = _remote_child(moves, cut_task, cut_session, state)
    assert moves.run() == 0
    assert moves.mark(cut_session).requested_at is None
    assert moves.desk.rows("SELECT move_after_turn IS NOT NULL FROM hub.task WHERE id = %s", cut_task) == [(True,)]
    moves.desk.execute("UPDATE hub.session SET state = 'suspended' WHERE id = %s", other)
    assert moves.run() == 1
    assert moves.mark(cut_session).cut


def _reported(moves: Moves, child: str, state: str, **extra: Any) -> None:
    """`B`, the child's device, reports the child's `state` through the outbox (`jobs` with it, ADR-631 section 5)."""
    seq = moves.outbox.position(moves.room) + 1
    statuses = moves.outbox.statuses(moves.outbox.transition(seq, child, state, **extra), device=moves.room)
    assert statuses == [(seq, "ok", None)], statuses


def _reported_busy(moves: Moves, task: str) -> tuple[str | None, bool]:
    with moves.desk.hub.pool.connection() as connection:
        return marks.busy(connection, task), marks.remote_child_reported_busy(connection, task)


def test_an_idle_remote_child_with_an_open_instruction_keeps_the_task_from_a_release(moves: Moves) -> None:
    """Step 4's rows through `marks.busy` (`remote_child_reported_busy` answers with `remote.busy`): the hub placed a
    child on `B` and its device has not accepted the child's request yet - the task is not released, also while the
    child is listed `idle`; once `B` accepted it (and the request ended) the task moves."""
    task, session = moves.task(state="working")
    moves.desk.hub.clock.advance(1)
    request, answer = moves.ops.decide(session, "subagent.request")
    assert answer.get("child_elsewhere") is True
    child = str(answer["child_session_id"])
    moves.desk.scene.sessions[child] = (task, moves.desk.wg)
    moves.idle(session)
    moves.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", child)
    moves.make_short()
    assert _reported_busy(moves, task) == ("remote_child", True)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    seq = moves.outbox.position(moves.room) + 1
    body = {"operation_id": request, "session_id": child, "step": "accepted", "at": moves.outbox.now(-0.01)}
    assert moves.outbox.statuses(item(seq, "child_prompt", body), device=moves.room) == [(seq, "ok", None)]
    assert _reported_busy(moves, task) == ("operation", False)  # the request itself is still executing
    moves.ops.finish(request, "succeeded")
    assert _reported_busy(moves, task) == (None, False)
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


def test_an_idle_remote_child_that_worked_keeps_the_task_until_it_ends(moves: Moves) -> None:
    """A child on `B` that worked may hold files git does not, and it ends with the main session: the task is neither
    released nor cut while the child has not ended, also `idle` or `suspended`."""
    task, session = moves.task()
    child = _remote_child(moves, task, session, "prompt_delivering")
    moves.desk.scene.sessions[child] = (task, moves.desk.wg)
    _reported(moves, child, "working")
    _reported(moves, child, "idle")
    moves.make_short()
    assert _reported_busy(moves, task) == ("remote_child", False)
    assert moves.run() == 0
    moves.desk.execute("UPDATE hub.session SET state = 'suspended' WHERE id = %s", child)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    moves.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", child)
    assert _reported_busy(moves, task) == (None, False)
    assert moves.run() == 1


def test_an_idle_remote_child_with_a_running_job_keeps_the_task_from_a_cut(moves: Moves) -> None:
    """Step 4's `hub.child_jobs` through `marks.cut_prompt`: `B` reports a job running in a work VM of an idle child
    of the task - its waiting turn is not cut, the task waits for the end of the turn; once `B` reports that no job
    runs any more, the turn is cut."""
    task, session, _prompt = _cut_scene(moves)
    child = _remote_child(moves, task, session, "idle")
    moves.desk.scene.sessions[child] = (task, moves.desk.wg)
    _reported(moves, child, "idle", jobs=True)
    assert _reported_busy(moves, task)[1] is True
    with moves.desk.hub.pool.connection() as connection:
        assert marks.cut_prompt(connection, task, session) is None
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    _reported(moves, child, "idle", jobs=False)
    assert _reported_busy(moves, task)[1] is False
    assert moves.run() == 1
    assert moves.mark(session).cut


def test_a_child_placed_on_a_device_and_not_yet_started_books_its_room(moves: Moves) -> None:
    """The starts in flight of section 1 (`room.unstarted_mib`: the children step 4 placed, `placement.booked_mib`):
    a child placed on `B` whose VM `B` has not reported leaves the task no room there; once it ended, the task moves
    there. A move counts it once: the booking of the moves themselves does not include it."""
    task, session = moves.task()
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 12000})  # the task's 4096 MiB fit, not with a child
    moves.make_short()
    child = _remote_child(moves, task, session, "idle")
    with moves.desk.hub.pool.connection() as connection:
        assert room.unstarted_mib(connection, moves.room.id, moves.now()) == placement.CHILD_MIB
        assert room.booked_mib(connection, moves.room.id, moves.now()) == placement.CHILD_MIB
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    moves.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", child)
    with moves.desk.hub.pool.connection() as connection:
        assert room.unstarted_mib(connection, moves.room.id, moves.now()) == 0
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


def test_the_bound_compares_hub_times_only(moves: Moves) -> None:
    """An operation the device dated before the turn began (its clock may run behind) but that the hub registered
    after it recorded the turn's delivery counts (ADR-631 section 6 step 2: no clocks of two machines are compared)."""
    _task, session, _prompt = _cut_scene(moves)
    moves.desk.hub.clock.advance(1)
    body = moves.ops.request(session, "github.comment")
    body["requested_at"] = format_time(moves.now() - timedelta(seconds=30))
    assert moves.ops.register(body).status_code == 200
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None


def test_a_prompt_path_and_a_concurrent_transition_of_the_same_task_do_not_deadlock(moves: Moves) -> None:
    task, session = moves.task()
    moves.make_short()
    errors: list[BaseException] = []

    def prompt() -> None:
        try:
            moves.prompt(task)
        except BaseException as error:
            errors.append(error)

    def transition() -> None:
        try:
            moves.desk.transition(session, "suspended")
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=prompt), threading.Thread(target=transition)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []


# --- the ends of a moved session, the stored need and a turn that waits for its move (Review 2) ---


def _moved(moves: Moves) -> tuple[str, str, str]:
    """A task moved from `S` to `B` by a prompt during the request: `(task, released session, next session)`; the next
    session's first transition carries `device_short`."""
    task, session = moves.task()
    moves.make_short()
    moves.prompt(task)
    moves.answer(session, "releasing")
    moves.end(session)
    successor = moves.mains(task)[1][0]
    assert moves.mains(task)[1][1:] == ("requested", moves.room.id, session)
    assert moves.desk.rows(
        "SELECT reason FROM hub.session_transition WHERE session_id = %s ORDER BY seq LIMIT 1", successor
    ) == [(marks.REASON,)]
    return task, session, successor


def _moved_rows(moves: Moves, task: str) -> int:
    return len([row for row in audit_rows(moves.desk, "task.moved") if row[2] == task])


def test_a_failed_start_of_a_moved_session_creates_no_next_session(moves: Moves) -> None:
    """The next session of a move fails its start (`model_access_unavailable`, no attempt due): its first
    transition's `device_short` is no release, so like an unmoved session's failed start it creates no session and
    writes no `task.moved` - before, each failed start created the next one, without end."""
    task, _session, successor = _moved(moves)
    moves.desk.transition(successor, "failed", prompts.MODEL_RETRY_REASON, device=moves.room)
    assert [row[1] for row in moves.mains(task)] == ["stopped", "failed"]
    with moves.desk.hub.pool.connection() as connection:
        assert prompts.released(connection, successor, moves.now()) is None
        assert prompts.move_plan(connection, successor, moves.now()) is None
    assert _moved_rows(moves, task) == 1


def test_a_later_end_of_a_moved_session_with_a_waiting_prompt_is_no_move(moves: Moves) -> None:
    """Three hours after the move, nothing short: the device stops the moved session while a prompt waits there. The
    next session is placed by the scheduler as after every end (no `moved_from`) and no second `task.moved` is
    written."""
    task, _session, successor = _moved(moves)
    moves.desk.walk(successor, "vm_assigning", "prompt_delivering", "working", "idle", device=moves.room)
    moves.desk.hub.clock.advance(3 * 3600)
    moves.desk.execute("DELETE FROM hub.device_vm_queue")
    moves.desk.online(moves.short, ROOM)
    moves.desk.online(moves.room, ROOM)
    follow = moves.prompt(task)
    assert follow in moves.pending(moves.room)
    moves.desk.transition(successor, "stopped", device=moves.room)
    found = moves.mains(task)
    assert len(found) == 3
    assert found[2][3] is None
    assert [p.event_id for p in moves.routed(task)[found[2][0]].pending] == [follow]
    assert _moved_rows(moves, task) == 1


def test_a_follow_up_after_a_normal_end_of_a_moved_session_is_no_move(moves: Moves) -> None:
    """The moved session ends normally with nothing waiting, and a follow-up comes within `MOVE_COOLDOWN`: it is no
    pending move (`pending_move`), so the scheduler places the new main session (no `moved_from`) and no second
    `task.moved` is written."""
    task, _session, successor = _moved(moves)
    moves.desk.walk(successor, "vm_assigning", "prompt_delivering", "working", "idle", device=moves.room)
    moves.desk.transition(successor, "stopped", device=moves.room)
    assert len(moves.mains(task)) == 2
    moves.desk.hub.clock.advance(60)
    with moves.desk.hub.pool.connection() as connection:
        assert prompts.pending_move(connection, successor, moves.now()) is None
        assert prompts.task_move_plan(connection, task, moves.now()) is None
        assert prompts.move_plan(connection, None, moves.now()) is None
    moves.prompt(task)
    found = moves.mains(task)
    assert len(found) == 3
    assert found[2][3] is None
    assert _moved_rows(moves, task) == 1


def test_the_start_that_caused_a_cut_stays_booked_after_the_device_withdrew_it(moves: Moves) -> None:
    """ADR-631 section 6 step 3: the task needs its work VM and its waiting start at the request (4096 + 4096 MiB),
    stored on the mark (`release_need_mib`). The device withdraws the start at the cut: the open mark still books the
    whole need on `B`, and so does the next session there until it has a VM."""
    task, session, _prompt = _cut_scene(moves)
    assert _need(moves, task) == 8192
    assert moves.run() == 1
    assert moves.desk.rows("SELECT release_need_mib FROM hub.session WHERE id = %s", session) == [(8192,)]
    moves.queue(moves.short)  # the task's start is withdrawn: only another task's start waits
    assert moves.mark(session).open
    assert (_need(moves, task), _booked(moves, moves.room)) == (8192, 8192)
    moves.answer(session, "cutting")
    moves.end(session, cut=moves.mark(session).prompt_event_id)
    successor = moves.mains(task)[1][0]
    assert moves.mains(task)[1][1:] == ("requested", moves.room.id, session)
    assert (_need(moves, task), _booked(moves, moves.room), _booked(moves, moves.room, without=task)) == (8192, 8192, 0)
    vm = moves.desk.vm(moves.room, "running")
    moves.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, successor)
    assert (_need(moves, task), _booked(moves, moves.room)) == (0, 0)


def test_a_mark_cleared_without_a_move_books_nothing_more(moves: Moves) -> None:
    """`busy` clears the mark: the stored need is booked no more, the task needs what it holds now."""
    task, session, _prompt = _cut_scene(moves)
    assert moves.run() == 1
    moves.queue(moves.short)
    moves.answer(session, "busy")
    assert (_need(moves, task), _booked(moves, moves.room)) == (4096, 0)


def test_a_turn_that_waits_for_its_move_is_not_asked_again(moves: Moves) -> None:
    """After `busy` to a cut the task waits for its move after the turn (`move_after_turn`): the next rounds ask no cut
    of that turn - its prompts are listed, its operations accepted, and the round asks the other tasks instead (it
    does not count against `REBALANCE_PER_ROUND`). The end of the turn asks for the release."""
    task, session, _prompt = _cut_scene(moves)
    assert moves.run() == 1
    moves.answer(session, "busy")
    with moves.desk.hub.pool.connection() as connection:
        assert rebalance.refused_cut(connection, task, session) is True
    others = []
    for _index in range(2):
        moves.desk.hub.clock.advance(1)
        others.append(moves.task()[1])
    for _round in range(3):
        moves.desk.hub.clock.advance(rebalance.INTERVAL_SECONDS)
        moves.desk.online(moves.room, ROOM)
        moves.make_short(task=task)
        asked = moves.run()
        assert not moves.mark(session).open
        assert asked == (2 if _round == 0 else 0)
    assert all(moves.mark(other).open for other in others)
    assert moves.desk.rows("SELECT move_after_turn IS NOT NULL FROM hub.task WHERE id = %s", task) == [(True,)]
    follow = moves.prompt(task)
    assert follow in moves.pending(moves.short)
    response = moves.ops.register(moves.ops.request(session, "github.get_issue"))
    assert response.status_code == 200, response.text
    moves.desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE session_id = %s", session)
    moves.idle(session)
    assert moves.mark(session).open
    assert moves.desk.rows("SELECT move_after_turn FROM hub.task WHERE id = %s", task) == [(None,)]


def test_a_cut_refused_in_an_earlier_turn_does_not_keep_this_turn_from_a_cut(moves: Moves) -> None:
    """The device answered `busy` to a cut of an earlier turn and the end of that turn found the task busy, so
    `move_after_turn` is still set: the refusal belongs to that turn, and the waiting turn now is cut."""
    task, session, _prompt = _cut_scene(moves)
    earlier = moves.now() - timedelta(hours=1)
    moves.desk.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_closed_at = %s, release_target = %s,"
        " release_cut = true, release_event_id = %s, release_outcome = 'busy', release_need_mib = 4096 WHERE id = %s",
        earlier,
        earlier,
        moves.room.id,
        new_id(),
        session,
    )
    moves.desk.execute("UPDATE hub.task SET move_after_turn = %s WHERE id = %s", earlier, task)
    with moves.desk.hub.pool.connection() as connection:
        assert rebalance.refused_cut(connection, task, session) is False
    assert moves.run() == 1
    assert (moves.mark(session).open, moves.mark(session).cut) == (True, True)


def test_open_moves_spread_even_when_the_first_target_has_room_for_both(moves: Moves) -> None:
    second = moves.device()
    tasks = [moves.task(away=(second,)) for _ in range(2)]
    moves.desk.online(moves.room, ROOM, load=(1, 1))
    moves.desk.online(second, ROOM, load=(20, 20))
    moves.make_short()
    assert moves.run() == 2
    assert {moves.mark(session).target for _, session in tasks} == {moves.room.id, second.id}


@dataclass(frozen=True)
class _Ranked:
    """A candidate of a plan as `room.pick` reads it: its device, capacity, reservations and occupancy."""

    device_id: str
    capacity: Capacity
    reserved: disk.Reserved = disk.NONE
    occupancy: int = 0


def test_a_pick_reads_every_ranked_candidate_in_one_batch_without_the_task_and_takes_the_first_with_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2 of #2651: no test pinned that `room.pick` reads the bookings of its ranked candidates in one batch
    (`booked_many`) without the moved task's own (`without=chosen.task_id`) and takes the first that still has room, so
    a return to one read per candidate (`booked_mib`) or a lost `without` passed every test. Three candidates with
    9,000 MiB free for a need of 4,096 MiB: the first ranked is booked full, the second and third have room."""
    now = parse_time("2026-12-28T00:00:00.000Z")
    free = Capacity.of({**ROOM, "memory_free_mib": 9000})
    ranked = [_Ranked(name, free) for name in ("dev-a", "dev-b", "dev-c")]
    targets = tuple(Placement(item.device_id, 1000) for item in ranked)
    chosen = room.Plan("task-moved", "dev-source", 4096, targets, tuple(cast(Any, ranked)), False)
    batches: list[tuple[list[str], Any, Any]] = []

    def booked_many(_connection: Any, devices: list[str], at: Any, *, without: Any = None) -> dict[str, int]:
        batches.append((list(devices), at, without))
        return {device: 6000 if device == "dev-a" else 0 for device in devices}

    def one_by_one(*_args: Any, **_kwargs: Any) -> int:
        raise AssertionError("a pick reads its bookings in one batch (`room.booked_many`)")

    monkeypatch.setattr(load, "task_model", lambda _connection, _task: False)
    monkeypatch.setattr(occupancy, "counts", lambda _connection, devices: dict.fromkeys(devices, 0))
    monkeypatch.setattr(room, "with_image_memory", lambda _connection, items: items)
    monkeypatch.setattr(room, "eligible", lambda items, _now: [(item, None) for item in items])
    monkeypatch.setattr(room, "delayed", lambda _item: False)
    monkeypatch.setattr(room, "booked_many", booked_many)
    monkeypatch.setattr(room, "booked_mib", one_by_one)
    assert room.pick(cast(Any, None), chosen, now) == targets[1]
    assert batches == [(["dev-a", "dev-b", "dev-c"], now, "task-moved")]
    assert room.pick(cast(Any, None), chosen, now, prefer="dev-c") == targets[2]
    assert batches[1] == (["dev-c", "dev-a", "dev-b"], now, "task-moved")


FULL_MOVE_MIB = ROOM["memory_free_mib"] + 1
"""The need of a move that leaves its target no room: more than the free RAM of a device with `ROOM`."""
PICKER = "capacity.rebalance"
TASK_ROW = "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s"


def _pick_statements(moves: Moves, monkeypatch: pytest.MonkeyPatch, chosen: room.Plan) -> tuple[Any, int]:
    """The answer of one pick of `chosen` in a transaction of its own under the audit lock, as the job makes it, and
    how many statements the pick sent, by the hub's own figures (`agent_hub.http.timing`)."""
    figures = timing.Timings()

    def sent() -> int:
        return sum(item.count for item in figures.snapshot().statements if item.owner == f"job {PICKER}")

    with monkeypatch.context() as patched:
        patched.setattr(timing, "TIMINGS", figures)
        with timing.attributed(PICKER), transaction(moves.desk.hub.pool) as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            before = sent()
            answer = room.pick(connection, chosen, moves.now())
            return answer, sent() - before


def test_the_statements_of_a_pick_grow_with_neither_its_candidates_nor_the_moves_booking_them(
    moves: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`room.pick` sends the same number of statements for two candidates booked by two moves as for four booked by
    four. Every candidate is booked full, so each pick weighs all of them and answers None: a read per candidate or
    per moving task anywhere below the pick would send more for the larger plan."""
    others = tuple(moves.device() for _ in range(3))
    task, _session = moves.task(away=others)
    booking = [moves.task(away=others)[1] for _ in range(4)]
    with moves.desk.hub.pool.connection() as connection:
        found = connection.execute(TASK_ROW, (task,)).fetchone()
        assert found is not None
        source = room.device(connection, moves.short.id, moves.now())
        online = moves.context.config.device_online_seconds
        many = room.plan(connection, TaskRow(*found), source, moves.now(), online)
    assert {item.device_id for item in many.candidates} == {moves.room.id, *(device.id for device in others)}
    for session, candidate in zip(booking, many.candidates, strict=True):
        moves.desk.execute(
            "UPDATE hub.session SET release_target = %s, release_requested_at = %s, release_closed_at = NULL,"
            " release_need_mib = %s, release_cut = false WHERE id = %s",
            candidate.device_id,
            moves.now(),
            FULL_MOVE_MIB,
            session,
        )
    few = replace(many, candidates=many.candidates[:2], judged=many.judged[:2])
    answer, statements = _pick_statements(moves, monkeypatch, few)
    assert answer is None
    assert statements > 0
    assert _pick_statements(moves, monkeypatch, few) == (None, statements)
    assert _pick_statements(moves, monkeypatch, many) == (None, statements)
