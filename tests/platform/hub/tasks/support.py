"""Test support of the tasks, sessions, scheduler and workgroups suites (U-HUB-tasks, U-HUB-scheduler).

`Desk` wraps the events scene (`tests/platform/hub/events/support.py`: an org with `admin`, `writer`, `reader`,
`stranger` and two org devices `device` and `other_device` assigned to the workgroup `wg`) and adds what the tasks
area needs: device presence and capacity rows (as the live channels of HUB-07 store them), VM rows (as the outbox
stores them), task creation and prompts through the browser API, and session transitions through
`agent_hub.sessions.transitions.apply` (as the outbox calls it), with the effects sent after the commit.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from psycopg.types.json import Jsonb

from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions.transitions import Applied, apply
from agent_hub.stream.presence import record_load
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.tasks import kept
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.events.support import Json, Scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.scheduler_hold import SCHEDULER_HELD
from tests.platform.hub.seeding import storing

CAPACITY = {
    "vm_memory_budget_mib": 65536,
    "vm_memory_used_mib": 8192,
    "vm_slots_total": 8,
    "vm_slots_free": 7,
    "pool_ready": 2,
}
LOAD = (25, 13)
"""The load measurement a device of these suites reports unless a test says otherwise: CPU use and RAM use in percent
(its score is 25; devices with the same occupancy and score take turns, no device ID is preferred, ADR-1452)."""
CODEX = {"agent_program": "codex-app-server", "provider_family": "openai", "access_kind": "api_key"}
"""The combination of a task of the second program: its sessions share no VM with the ones of the first (ADR-3028)."""
HINT_SCHEMAS = {
    "session.start": "ws/device/session.start.json",
    "session.control": "ws/device/session.control.json",
    "prompt": "ws/device/prompt.json",
}
FRAME_SCHEMAS = {"task": "ws/sse/task.json", "session": "ws/sse/session.json"}


@dataclass
class Desk:
    """The scene plus helpers of the tasks suites (module docstring)."""

    scene: Scene

    @classmethod
    def build(cls, world: World) -> Desk:
        return cls(Scene.build(world))

    @property
    def hub(self) -> Any:
        return self.scene.world.hub

    @property
    def wg(self) -> str:
        return self.scene.wg

    @property
    def org(self) -> str:
        return self.scene.org

    # --- rows ---

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return self.scene.world.rows(query, *params)

    def execute(self, query: str, *params: object) -> None:
        with storing(self.hub.pool) as connection:
            connection.execute(query, params)

    def online(
        self,
        device: Actor,
        capacity: Mapping[str, int] | None = None,
        *,
        seen: datetime | None = None,
        load: tuple[int, int] | None = LOAD,
    ) -> None:
        """A presence row with a fresh heartbeat (or `seen`), the reported capacity and - unless `load` is None - the
        load measurement of that heartbeat (CPU use and RAM use in percent, ADR-819), stored as the hub stores it."""
        now = self.hub.clock()
        # a connection of a runner of this release, whose version the live channel judged (KONZEPT E-89)
        self.execute(
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at,"
            " runner_reported) VALUES (%s, 'test', %s, %s, true) ON CONFLICT (device_id) DO UPDATE SET"
            " last_heartbeat_at = EXCLUDED.last_heartbeat_at, disconnected_at = NULL, runner_reported = true",
            device.id,
            now,
            seen or now,
        )
        self.set_capacity(device, capacity or CAPACITY)
        if load is not None:
            self.measure(device, *load, at=seen)

    def measure(self, device: Actor, cpu_use_pct: int, memory_use_pct: int, *, at: datetime | None = None) -> datetime:
        """A load measurement of the device received at `at` (default: the hub's clock), through the hub's own
        `record_load`. The history holds one row per device and time and the clock of a test may stand still, so a
        further measurement at the hub's clock is stored one microsecond after the device's newest one (a measurement
        at a given `at` that is stored already stays as it is). Returns the time it was stored with."""
        when = at or self.hub.clock()
        with self.hub.pool.connection() as connection, connection.transaction():
            newest = connection.execute(
                "SELECT max(measured_at) FROM hub.device_load WHERE device_id = %s", (device.id,)
            ).fetchall()[0][0]
            if at is None and newest is not None and newest >= when:
                when = newest + timedelta(microseconds=1)
            record_load(connection, UUID(device.id), when, cpu_use_pct, memory_use_pct)
        return when

    def load(self, device: Actor) -> tuple[int, datetime] | None:
        """The current load score of the device and its time (`hub.device`); None without a measurement."""
        ((value, measured_at),) = self.rows(
            "SELECT load_score, load_measured_at FROM hub.device WHERE id = %s", device.id
        )
        return None if value is None else (int(value), measured_at)

    def offline(self, device: Actor) -> None:
        """The device's connection ends: the hub keeps the row with its last contact time
        (agent_hub.stream.presence)."""
        self.execute(
            "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s AND disconnected_at IS NULL",
            self.hub.clock(),
            device.id,
        )

    def set_capacity(self, device: Actor, capacity: Mapping[str, int]) -> None:
        self.execute("UPDATE hub.device SET capacity = %s WHERE id = %s", Jsonb(dict(capacity)), device.id)

    def vm(self, device: Actor, state: str, wg: str | None = None) -> str:
        """A VM row of the device for the workgroup."""
        vm_id = "vm-" + new_id().replace("-", "")[-8:]
        now = self.hub.clock()
        self.execute(
            "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
            " state_at) VALUES (%s, %s, %s, %s, 'golden-1', 4, 8192, 20, %s, %s)",
            vm_id,
            device.id,
            wg or self.wg,
            state,
            now,
            now,
        )
        return vm_id

    def full_vm(self, device: Actor) -> str:
        """A running VM of the workgroup that takes no further session: it runs for longer than its first minute and
        no sample says what it has free (ADR-3028)."""
        vm_id = self.vm(device, "running")
        self.execute("UPDATE hub.vm SET created_at = created_at - interval '1 hour' WHERE id = %s", vm_id)
        return vm_id

    # --- browser API ---

    def task_events(self, actor: Actor, task: str, wg: str | None = None) -> list[Json]:
        scope = wg or self.wg
        meta = self.scene.wg_event(actor, "task.meta", task=task, scope_id=scope, wg=scope)
        prompt = self.scene.wg_event(actor, "prompt", task=task, scope_id=scope, wg=scope)
        return [meta, prompt]

    def create(
        self,
        actor: Actor,
        task: str | None = None,
        *,
        wg: str | None = None,
        events: list[Json] | None = None,
        program: Json | None = None,
        **options: Any,
    ) -> httpx.Response:
        """`POST /v1/tasks`; `program`: the combination the task is pinned to (`CODEX`)."""
        task_id = task or new_id()
        body = {"task_id": task_id, "wg_id": wg or self.wg, "events": events or self.task_events(actor, task_id, wg)}
        body |= program or {}
        return actor.browser.post("/v1/tasks", json=body, **options)

    def started(self, actor: Actor | None = None, *, program: Json | None = None) -> tuple[str, str]:
        """A created task and its main session (the caller made a device available)."""
        response = self.create(actor or self.scene.writer, program=program)
        assert response.status_code == 200, response.text
        body = response.json()
        return body["task"]["task_id"], body["session"]["session_id"]

    def prompt_event(self, actor: Actor, task: str) -> Json:
        return self.scene.prompt(actor, task)

    def prompt(self, actor: Actor, task: str, event: Json | None = None, **options: Any) -> httpx.Response:
        return actor.browser.post(
            f"/v1/tasks/{task}/prompts", json={"event": event or self.prompt_event(actor, task)}, **options
        )

    # --- runner side ---

    def transition(
        self,
        session: str,
        state: str,
        reason: str | None = None,
        *,
        device: Actor | None = None,
        at: datetime | None = None,
        **details: Any,
    ) -> Applied:
        """A transition as the outbox applies it (reported by `device`, default the scene's device). A main session it
        creates is placed by the scheduler's worker right after it (ADR-2431 decision 10): waited for here as the test
        client waits after the route (`tests/platform/hub/conftest.placed_after_the_answer`), not while a test holds
        the worker."""
        reporter = device or self.scene.device
        now = self.hub.clock()
        with self.hub.pool.connection() as connection, connection.transaction():
            applied = apply(
                connection,
                session,
                state,
                reason,
                at or now - timedelta(milliseconds=40),
                received_at=now,
                reported_by=reporter.id,
                **details,
            )
        applied.effects.flush()
        if not SCHEDULER_HELD.is_set():
            scheduler_signals.wait()
        return applied

    def walk(self, session: str, *states: str, device: Actor | None = None) -> None:
        for state in states:
            self.transition(session, state, device=device)

    def session(self, session: str) -> Json:
        response = self.scene.writer.browser.get(f"/v1/sessions/{session}")
        assert response.status_code == 200, response.text
        return dict(response.json()["session"])

    def task(self, task: str) -> Json:
        response = self.scene.writer.browser.get(f"/v1/tasks/{task}")
        assert response.status_code == 200, response.text
        return dict(response.json()["task"])

    def placed(self, response: httpx.Response) -> Json:
        """The answer of `POST /v1/tasks` with its task and main session as they stand once the scheduler's worker
        placed the session right after the answer (ADR-2431 decision 9 as amended; the test client waits for it,
        `tests/platform/hub/conftest.placed_after_the_answer`): the answer itself names the session waiting, so the
        device, the estimate and a reason the placement found are read here."""
        assert response.status_code == 200, response.text
        body = dict(response.json())
        task, session = body["task"]["task_id"], body["session"]["session_id"]
        return {**body, "task": self.task(task), "session": self.session(session)}


def hints(published: MemoryPublisher, device: Actor | None = None, kind: str | None = None) -> list[Json]:
    """The device hints sent (checked against their contracts), as `{"type", ...}` frames."""
    found = []
    for item in published.items():
        if item.audience.kind != "device" or item.frame not in HINT_SCHEMAS:
            continue
        frame = {"type": item.frame, **item.data}
        contracts_registry().validate(HINT_SCHEMAS[item.frame], frame)
        if (device is None or str(item.audience.id) == device.id) and (kind is None or item.frame == kind):
            found.append(frame)
    return found


def frames(published: MemoryPublisher, frame: str) -> list[Json]:
    """The browser frames of one type (checked against their contracts)."""
    found = []
    for item in published.items():
        if item.audience.kind == "org" and item.frame == frame:
            contracts_registry().validate(FRAME_SCHEMAS[frame], dict(item.data))
            found.append(dict(item.data))
    return found


def settle_counts(desk: Desk, passes: int = 200) -> None:
    """Run the job `tasks.counts` (`agent_hub.tasks.kept.run`) in the test process until every workgroup is `ready`
    and nothing is marked since its watermark, as the hub's job does after a deploy. A test whose workgroups hold more
    than `kept.PRESENT_MAX` tasks needs it before it reads figures of the counters without a query or a grouping: until
    then they answer `counting` (contracts/changes/KEPT-COUNTS.md)."""
    run_until_settled(desk, kept, passes=passes)


SETTLE_SECONDS = 60.0
"""How long `run_until_settled` waits for older transactions at most: a `DROP DATABASE` of another test process took up
to 18.8 s on the disk of a test VM."""
_RUNNING = (
    "SELECT string_agg('transaction ' || l.transactionid || ' of process ' || l.pid || ' in database '"
    " || coalesce(a.datname, '(none)'), '; ' ORDER BY age(l.transactionid) DESC) FROM pg_catalog.pg_locks l"
    " LEFT JOIN pg_catalog.pg_stat_activity a ON a.pid = l.pid WHERE l.locktype = 'transactionid' AND l.granted"
    " AND l.mode = 'ExclusiveLock' AND l.pid <> pg_catalog.pg_backend_pid()"
)
"""The transactions that run now on the whole server, the oldest first."""


def run_until_settled(desk: Desk, job: Any, *, passes: int = 200, seconds: float = SETTLE_SECONDS) -> None:
    """Run the job of the kept counts (`job`, the module `kept` or its previous release) until every workgroup is
    `ready` and nothing is marked since its watermark.

    The job moves its watermark only up to the oldest transaction that runs on the whole server, also in the database
    of another test process. So the passes count only once every transaction older than this call has ended, which is
    waited for up to `seconds`; a job that does not settle in `passes` passes after that fails."""
    context = desk.hub.app.state.hub
    with context.pool.connection() as connection:
        before = connection.execute(f"SELECT {kept.XMAX_SQL}").fetchone()[0]
    end = time.monotonic() + seconds
    made = 0
    while made < passes:
        job.run(context)
        with context.pool.connection() as connection:
            marked = job.status(connection, [UUID(desk.wg)])["job"]["marked"]
            building = connection.execute("SELECT count(*) FROM hub.task_count_wg WHERE state <> 'ready'").fetchone()[0]
            oldest = connection.execute(kept.XMIN_SQL).fetchone()[0]
            running = connection.execute(_RUNNING).fetchone()[0] if oldest < before else None
        if marked == 0 and building == 0:
            return
        if oldest >= before:
            made += 1
            continue
        if time.monotonic() > end:
            raise AssertionError(
                f"the job is held back: a transaction older than {before} did not end within {seconds} s: {running}"
            )
        time.sleep(0.05)
    raise AssertionError(
        f"the job did not settle in {passes} passes after every older transaction had ended:"
        f" {marked} tasks marked, {building} workgroups building"
    )


def audit_rows(desk: Desk, action: str) -> list[tuple[Any, ...]]:
    """`(actor_kind, actor_id, target_id, detail)` of the audit rows of an action, checked against the detail
    contract."""
    found = desk.rows(
        "SELECT actor_kind, actor_id, target_id, detail FROM hub.audit WHERE action = %s ORDER BY seq", action
    )
    for row in found:
        contracts_registry().validate(f"audit/{action}.json", row[3])
    return found
