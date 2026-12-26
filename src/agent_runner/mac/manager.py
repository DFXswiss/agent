"""Dedicated Macs of this runner (ADR-325; docs/platform/spec/17-dedicated-mac.md sections 2 to 7).

`Macs` owns the stock of the device and every dedicated Mac:

- **request** (`mac.request` executor): the live Mac of the scope is returned (`created:false`, its `until` extended to
  at least now + duration); otherwise the request waits FIFO for a free box (at most `decisions.queue.mac_s`, then
  `timeout`, retryable), announcing its place with a `mac.state` `waiting` event whenever place or reason change. A
  free box is booked with its allocation in one transaction (`records.allocate`): exclusive by database rule. The
  runner then creates the allocation's own administrator account on the box (`agent-<8 hex>`) and writes `mac.state`
  `assigned`.
- **release** (`mac.release`, idle, expiry, session end, task close, credit, an unreachable box): the open runs are
  recorded (`lost` while running), `mac.state` `released` with the runtime written, and the box
  goes to **erasing** at once.
- **erase pass**: asks the box's eraser (`erase.Eraser`) how far it is; a box whose erase is done is **verified**
  (`verify`: new host key, new generation, no account but the controller's, no `/workspace`, the helper answers) and
  only then becomes `free`; anything else leaves it `failed` with the reason for the operator. The new host key is
  pinned only once the operator confirmed its fingerprint, read on the box itself (`agent-runner mac ready NAME
  --host-key SHA256:...`); until then the box waits in `setup` with its screen offered. A box that waits for a
  click in Setup Assistant goes to `setup` and its screen is offered (`Deps.offer_screen`) until `agent-runner mac
  ready`. An answer that the erase's source confirmed the erase (`erase.Status.confirmed`) is recorded with it
  (`runner.mac_erase.confirmed_at`); `ready` verifies a box that a task used only after such a confirmed erase since
  that use. A failed MDM erase of a box cabled for DFU falls back to the DFU restore from the controller (`restore`,
  also requested by `restore(name)`: the device request `mac.restore` and `agent-runner mac restore`).
- **calls** of the work VM tools with `target: "mac"` (`journal.py` of the work VM area): resolved from the session
  that carried the call (a subagent only its own session Mac, a main session its own, else the task's), never from
  arguments. Commands, output, kill, status and the workspace mirror use the protocol of the work VM's job helper
  (`agent_runner.workvm.jobs`, `.sync`); every command is a `workvm.run` record with the `mac_id` as `workvm_id`.
- **restart**: allocations are kept (the box keeps the work); a Mac whose session or task is no longer active on this
  device is released, an unfinished release finished, a box left `assigned` without an allocation erased.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import secrets
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from agent_runner import bulkio
from agent_runner.errors import RunnerError
from agent_runner.mac import records
from agent_runner.mac.box import CONTROL_USER, Control, MacError, fingerprint
from agent_runner.mac.erase import Eraser, Status
from agent_runner.mac.records import Box, Mac
from agent_runner.operations import contentfree
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sessions import records as session_records
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import guest_features
from agent_runner.workvm import jobs, sync
from agent_runner.workvm import records as workvm_records
from agent_runner.workvm.jobs import JobView, Shell, WorkVmError
from agent_runner.workvm.manager import (
    ANSWER_RESERVE,
    CALL_MARGIN,
    NO_CREDIT,
    ON_MACHINE,
    RUN_OUTPUT_LIMIT,
    SYNC_LIMIT,
    SYNC_TIMEOUT,
    WORKSPACE,
    CallFailed,
    Identity,
    Run,
    below,
    export_directory,
    export_for_merge,
    import_directory,
    iso,
    remaining,
)

DEFAULT_DURATION_MINUTES = 240
QUEUE_POLL = 5.0
NO_STOCK = (
    "This execution device has no dedicated Macs in its stock. This is a state of the platform: tell the user that the"
    " operator adds Mac minis to the stock; use a work VM (workvm.request) for everything that runs on Linux."
)
NO_MAC = "No dedicated Mac: request one with request_operation type mac.request."
NO_VAULT = (
    "Vault items reach only work and test VMs (ADR-904 stage S1c), not the dedicated Mac; nothing ran. Run the command"
    " in the work VM (without target mac)."
)
NO_SSH = (
    "SSH keys of the vault are forwarded only into work VM jobs (ADR-904 stage S1d), not to the dedicated Mac; nothing"
    " ran. Run the command in the work VM (without target mac)."
)
RELEASING = "The dedicated Mac is being released. Request a new one with mac.request."
UNREADY = "The dedicated Mac did not answer as expected. Try again."
TIMEOUT = (
    "No dedicated Mac became free in time: every box of this device is assigned or being erased. Request it again;"
    " the request keeps no place after this answer."
)
PREPARE_FAILED = "The dedicated Mac could not be prepared; it is erased. Request again."
PREPARE_FAILED_REASON = "prepare_failed"
"""The release reason of a Mac whose box could not be prepared (`_prepare`; its `mac.state` event says `failed`): it
started nothing, so a replacement box of its booking takes over no minimum period from it
(20261214200312_mac_prepare_failed)."""
CANCELLED_REASON = "expired"
"""The release reason of a Mac whose booking a member cancelled before it started (`Macs.cancel`): the booking ended
at the cancel, so its Mac expired then (the events and the runner's records know no reason of their own for it)."""
OTHER_WORKGROUP = "This dedicated Mac is booked by another workgroup; nothing changed."
BOOKED = "workgroup"
"""The scope of a Mac that carries out a workgroup's booking (ADR-1106)."""
MEMBER_PURPOSE = "Booked for the workgroup by a member"
"""The purpose of a Mac a member booked in the web client (no request names one)."""


STALE = (
    "The booked Mac was given to another session of the workgroup or released after this request was decided; nothing"
    " changed."
    " Request it again."
)
"""A `mac.request` order older than the assignment the runner carried out (ADR-1106 section 3: only a higher number)."""


@dataclass(frozen=True)
class Plan:
    """What a booked Mac is allocated with: the booking, its end, its minimum period, the assignment's number, the
    purpose, the duration the request asked for (`duration`; None for a member's booking, whose duration the runner is
    not told) and the end of the minimum period a previous box of the booking already had (`taken_over`; None for the
    booking's first box)."""

    booking_id: str
    ends: datetime
    minimum: timedelta
    seq: int
    purpose: str
    duration: timedelta | None = None
    taken_over: datetime | None = None

    def period(self, now: datetime) -> tuple[datetime, datetime]:
        """`(minimum_until, until)` of a box allocated at `now`, as the hub counts them (ADR-1106 section 2,
        `agent_hub.macbooking.store.activate`): the booking's first box starts the booking, so its minimum period and
        the requested duration run from now, and the booking's end is never cut; a replacement box (the first one was
        lost) starts nothing - it takes over the booking's minimum period and never lasts past the booking's end. The
        hub's `ends_at` in the next desired state then sets the end (reconcile step `mac`)."""
        if self.taken_over is not None:
            return min(self.taken_over, self.ends), self.ends
        minimum_until = now + self.minimum
        return minimum_until, max(self.ends, now + (self.duration or timedelta(0)), minimum_until)


def _time(value: Any) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


WAIT_REASONS = ("all_assigned", "erasing", "no_stock")
SET_UP = (
    "set the box up, read its host key's fingerprint on the box (ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub),"
    " then run agent-runner mac ready {name} --host-key SHA256:..."
)
"""What a box in `setup` waits for: the operator's set-up (if any) and confirmation of its host key (ADR-325 §7)."""
UNASSIGNED = ("free", "setup", "failed")
"""The states of a box no task holds and no erase runs on: the operator may erase or restore it."""


@dataclass(frozen=True)
class Settings:
    idle_seconds: int
    queue_seconds: int
    lost_seconds: int


async def _no_emit(_identity: Identity, _kind: str, _body: Mapping[str, Any]) -> None:
    return None


def _never(_org_id: str) -> bool:
    return False


async def _no_offer(_box: Box, _problem: str) -> None:
    return None


@dataclass
class Deps:
    """Collaborators (injected; production wiring in `service.py`)."""

    db: Any
    settings: Settings
    now: Callable[[], datetime]
    control: Control
    shell_for: Callable[[Box], Shell]
    erasers: Mapping[str, Eraser]
    log: Callable[[str], None]
    emit: Callable[[Identity, str, Mapping[str, Any]], Awaitable[None]] = field(default_factory=lambda: _no_emit)
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    scratch: Path = field(default_factory=lambda: Path(tempfile.gettempdir()))
    exhausted: Callable[[str], bool] = field(default_factory=lambda: _never)
    offer_screen: Callable[[Box, str], Awaitable[None]] = field(default_factory=lambda: _no_offer)
    """Offers the screen of a box that waits for a click in Setup Assistant (ADR-325 section 6a); default: none."""
    screen_for: Callable[[Box], Any] | None = None
    """The box's own screen (`screen.MacScreen`) for the owner's `vnc.open` of kind `mac` (ADR-325 section 4)."""


def new_mac_id() -> str:
    return "mac-" + secrets.token_hex(4)


def new_account() -> str:
    return "agent-" + secrets.token_hex(4)


class Macs:
    def __init__(self, deps: Deps) -> None:
        self.deps = deps
        self.queue: list[str] = []
        self.last_call: dict[str, datetime] = {}
        self.lost: dict[str, datetime] = {}
        self.runs: dict[str, Run] = {}
        self.locks: dict[str, asyncio.Lock] = {}

    def _lock(self, mac_id: str) -> asyncio.Lock:
        return self.locks.setdefault(mac_id, asyncio.Lock())

    # -- request / release -------------------------------------------------------------------------------------

    async def request(
        self,
        session: LocalSession,
        params: Mapping[str, Any],
        *,
        triggered_by: str | None = None,
        order: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if order is not None:
            return await self._booked(session, params, order, triggered_by=triggered_by)
        scope = "session" if session.parent_id is not None else str(params.get("scope", "task"))
        duration = timedelta(minutes=int(params.get("duration_minutes", DEFAULT_DURATION_MINUTES)))
        started = self.deps.now()
        own = session.id if scope == "session" else None
        existing = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=own)
        if existing is not None:
            if existing.state != "assigned":
                raise OperationFailed("timeout", retryable=True, message=RELEASING)
            extended = await records.set_mac(
                self.deps.db,
                existing.id,
                expect=("assigned",),
                until=max(existing.until, started + duration),
                last_used_at=started,
            )
            box = await records.box(self.deps.db, existing.box_id)
            assert box is not None  # the foreign key
            return self._result(box, extended or existing, created=False, started=started)
        if self.deps.exhausted(session.org_id):
            raise OperationFailed("credit_exhausted", message=NO_CREDIT)
        counts = await records.stock(self.deps.db)
        if sum(counts.values()) - counts["retired"] == 0:
            raise OperationFailed("workvm_unavailable", message=NO_STOCK)

        def build(box: Box) -> Mac:
            return Mac(
                id=mac_id,
                box_id=box.id,
                scope=scope,
                task_id=session.task_id,
                session_id=own,
                requested_by=session.id,
                org_id=session.org_id,
                wg_id=session.wg_id,
                owner_id=session.owner_id,
                triggered_by=triggered_by,
                purpose=str(params["purpose"]),
                account=new_account(),
                state="assigned",
                created_at=self.deps.now(),
                last_used_at=self.deps.now(),
                until=self.deps.now() + duration,
            )

        mac_id = new_mac_id()
        waiting = Mac(
            id=mac_id,
            box_id="",
            scope=scope,
            task_id=session.task_id,
            session_id=own,
            requested_by=session.id,
            org_id=session.org_id,
            wg_id=session.wg_id,
            owner_id=session.owner_id,
            triggered_by=triggered_by,
            purpose=str(params["purpose"]),
            account="",
            state="waiting",
            created_at=started,
            last_used_at=started,
            until=started + duration,
        )
        box, mac = await self._wait_for_box(waiting, build)
        return await self._prepare(box, mac, started)

    # -- bookings of a workgroup (ADR-1106) ---------------------------------------------------------------------

    async def _booked(
        self, session: LocalSession, params: Mapping[str, Any], order: Mapping[str, Any], *, triggered_by: str | None
    ) -> dict[str, Any]:
        """Carry out the hub's booking order of a `mac.request` (`booking_id`, `ends_at`, `minimum_hours`): the
        booking's live Mac is handed to the session - the previous holder's running jobs end, the box keeps its account
        and files and is not erased, and no new minimum period starts -, or, without one, a free box is booked for the
        booking with the session as its holder. A Mac of the booking held by another workgroup is never handed over
        (the hub is not trusted: `records.set_holder` checks the workgroup as well)."""
        booking_id = str(order["booking_id"])
        ends = _time(order["ends_at"])
        seq = int(order["holder_seq"])
        started = self.deps.now()
        existing = await records.for_booking(self.deps.db, booking_id)
        if existing is not None:
            async with self._lock(existing.id):
                return await self._take(session, existing.id, ends, started, seq)
        if self.deps.exhausted(session.org_id):
            raise OperationFailed("credit_exhausted", message=NO_CREDIT)
        counts = await records.stock(self.deps.db)
        if sum(counts.values()) - counts["retired"] == 0:
            raise OperationFailed("workvm_unavailable", message=NO_STOCK)
        minimum = timedelta(hours=int(order["minimum_hours"]))
        duration = timedelta(minutes=int(params.get("duration_minutes", DEFAULT_DURATION_MINUTES)))
        plan, previous = await self._plan(
            booking_id, ends, minimum, seq=seq, purpose=str(params["purpose"]), duration=duration
        )
        if previous is not None and seq < previous.holder_seq:
            # an order decided before the assignment the lost box carried out books no replacement (ADR-1106 section 3)
            raise OperationFailed("timeout", retryable=True, message=STALE)
        waiting, build = self._booked_mac(session, plan, triggered_by, started)
        box, mac = await self._wait_for_box(waiting, build)
        return await self._prepare(box, mac, started)

    async def _plan(
        self,
        booking_id: str,
        ends: datetime,
        minimum: timedelta,
        *,
        seq: int,
        purpose: str,
        duration: timedelta | None,
    ) -> tuple[Plan, Mac | None]:
        """The plan of a box for the booking, and the booking's previous Mac; a booking that had a box before (lost,
        then ended) takes over its minimum period (`Plan.period`).
        A box that could not be prepared started nothing and is not taken over (`records.last_for_booking`)."""
        previous = await records.last_for_booking(self.deps.db, booking_id)
        taken_over = None if previous is None else previous.minimum_until
        return Plan(booking_id, ends, minimum, seq, purpose, duration, taken_over), previous

    def _booked_mac(
        self, session: LocalSession, plan: Plan, triggered_by: str | None, started: datetime
    ) -> tuple[Mac, Callable[[Box], Mac]]:
        """The waiting allocation of a booking with the session as its holder, and its builder for a free box."""
        mac_id = new_mac_id()
        minimum_until, until = plan.period(started)
        waiting = Mac(
            id=mac_id,
            box_id="",
            scope=BOOKED,
            task_id=session.task_id,
            session_id=None,
            requested_by=session.id,
            org_id=session.org_id,
            wg_id=session.wg_id,
            owner_id=session.owner_id,
            triggered_by=triggered_by,
            purpose=plan.purpose,
            account="",
            state="waiting",
            created_at=started,
            last_used_at=started,
            until=until,
            booking_id=plan.booking_id,
            minimum_until=minimum_until,
            holder_session_id=session.id,
            holder_task_id=session.task_id,
            holder_seq=plan.seq,
        )

        def build(box: Box) -> Mac:
            now = self.deps.now()
            minimum_until, until = plan.period(now)
            return dataclasses.replace(
                waiting,
                box_id=box.id,
                account=new_account(),
                state="assigned",
                created_at=now,
                last_used_at=now,
                until=until,
                minimum_until=minimum_until,
            )

        return waiting, build

    async def follow(self, entry: Mapping[str, Any]) -> None:
        """Carry out what the device state names of a booking (ADR-1106; reconcile step `mac`): a member's booking that
        has no box here yet gets one now if a box is free and no `mac.request` waits for one (else at the next desired
        state; it never waits and never passes the queue - also not the `mac.request` that created a booking, which the
        hub does not list while it is pending), and a holder a member assigned (`holder_seq` above the one carried out)
        gets the Mac. Nothing for a booking whose end passed. Only for a holder that is an active session of the
        booking's workgroup on this device: the hub is not trusted with another one."""
        holder, seq = entry.get("holder_session_id"), entry.get("holder_seq")
        if not isinstance(holder, str) or not isinstance(seq, int):
            return
        async with self.deps.db.connection() as conn:
            session = await session_records.get(conn, holder)
        if session is None or session.state in ("stopped", "failed") or session.wg_id != entry.get("wg_id"):
            return
        booking_id, ends, started = str(entry["booking_id"]), _time(entry["ends_at"]), self.deps.now()
        if ends <= started:
            return  # the booking ended; the hub closes it and lists it no more
        existing = await records.for_booking(self.deps.db, booking_id)
        if existing is not None:
            if seq > existing.holder_seq:
                async with self._lock(existing.id):
                    with contextlib.suppress(OperationFailed):  # being released or held by another workgroup
                        await self._take(session, existing.id, ends, started, seq)
            return
        if self.deps.exhausted(session.org_id) or self.queue:
            return
        minimum = timedelta(hours=int(entry["minimum_hours"]))
        plan, _previous = await self._plan(booking_id, ends, minimum, seq=seq, purpose=MEMBER_PURPOSE, duration=None)
        _waiting, build = self._booked_mac(session, plan, None, started)
        try:
            found = await records.allocate(self.deps.db, build)
        except RunnerError:
            return  # the booking or the holder got a Mac meanwhile (a request of the session)
        if found is not None:
            # a box that cannot be prepared is erased (`_prepare` logs it); the next desired state tries again, and
            # the reconcile step goes on with its other work
            with contextlib.suppress(OperationFailed):
                await self._prepare(found[0], found[1], started)

    async def cancel(self, booking_id: str, wg_id: str) -> None:
        """A member cancelled the booking before it started (ADR-1106 section 2; reconcile step `mac`): the Mac this
        device booked for it before the cancel reached it ends at once (`CANCELLED_REASON`), not at the end of its
        minimum period - nothing of it is paid. Only a Mac of the booking's workgroup; nothing without one."""
        found = await records.for_booking(self.deps.db, booking_id)
        if found is None or found.wg_id != wg_id or found.state != "assigned":
            return
        await self.end(found, reason=CANCELLED_REASON)

    async def _take(
        self, session: LocalSession, mac_id: str, ends: datetime, started: datetime, seq: int
    ) -> dict[str, Any]:
        """Hand the booking's live Mac to the session (`_booked`, `follow`), under the Mac's lock. An order whose number
        is not above the assignment carried out gives the Mac to no session but the one that holds it now (ADR-1106
        section 3), also while nobody holds it: a stale `mac.request` order fails retryable, and the agent's next
        request gets a new number."""
        existing = await records.mac(self.deps.db, mac_id)
        assert existing is not None  # rows of dedicated Macs are never deleted
        if existing.wg_id != session.wg_id:
            raise OperationFailed("rights_denied", message=OTHER_WORKGROUP)
        if existing.state != "assigned":
            raise OperationFailed("timeout", retryable=True, message=RELEASING)
        if seq <= existing.holder_seq and existing.holder_session_id != session.id:
            raise OperationFailed("timeout", retryable=True, message=STALE)
        box = await records.box(self.deps.db, existing.box_id)
        assert box is not None  # the foreign key
        if existing.holder_session_id not in (None, session.id):
            await self._hand_over(box, existing, reason="moved")
        held = await records.set_holder(
            self.deps.db,
            existing.id,
            wg_id=session.wg_id,
            session_id=session.id,
            task_id=session.task_id,
            at=started,
            seq=max(seq, existing.holder_seq),
        )
        if held is None:
            raise OperationFailed("timeout", retryable=True, message=RELEASING)
        minimum = held.minimum_until or started
        extended = await records.set_mac(
            self.deps.db, held.id, expect=("assigned",), until=max(held.until, ends, minimum)
        )
        current = extended or held
        if existing.holder_session_id != session.id:
            await self._emit_state(current, "assigned", box, reason="moved")
            self.deps.log(f"runner.mac moved mac_id={current.id} box={box.name} booking_id={current.booking_id}")
        return self._result(box, current, created=False, started=started)

    async def _hand_over(self, box: Box, mac: Mac, *, reason: str) -> None:
        """The holder of a booked Mac loses it (`moved` to another session of the workgroup, `released` by its
        `mac.release`, `session_ended`): its running jobs are ended (TERM) and recorded, a job that does not end is
        `lost`; the box, its account and its files stay - the booking and its data belong to the workgroup."""
        try:
            running = [job for job in await self._jobs(box) if job["state"] == "running"]
            for job in running:
                await self.deps.shell_for(box)(
                    jobs.kill_argv(str(job["job_id"]), "TERM"), stdin=None, timeout=10.0, limit=4096
                )
        except (WorkVmError, MacError, OSError) as error:  # an unreachable box: its runs are settled as lost below
            self.deps.log(f"runner.mac hand_over_kill_failed mac_id={mac.id} error={_code(error)}")
        await self._settle_runs(box, mac, at_teardown=True)
        await self._emit_state(mac, "released", box, reason=reason)

    async def _unhold(self, mac: Mac, *, reason: str) -> None:
        """The booked Mac's holder lets it go (`_hand_over`); the booking goes on without a holder."""
        async with self._lock(mac.id):
            current = await records.mac(self.deps.db, mac.id)
            if current is None or current.state != "assigned" or current.holder_session_id is None:
                return
            box = await records.box(self.deps.db, current.box_id)
            assert box is not None  # the foreign key
            await self._hand_over(box, current, reason=reason)
            await records.set_holder(
                self.deps.db, current.id, wg_id=current.wg_id, session_id=None, task_id=None, at=self.deps.now()
            )
        self.deps.log(f"runner.mac unheld mac_id={mac.id} reason={reason}")

    async def _wait_for_box(self, waiting: Mac, build: Callable[[Box], Mac]) -> tuple[Box, Mac]:
        """Wait FIFO for a free box (module docstring); announce place and reason while waiting."""
        ticket = secrets.token_hex(8)
        self.queue.append(ticket)
        deadline = self.deps.now() + timedelta(seconds=self.deps.settings.queue_seconds)
        announced: tuple[int, str] | None = None
        try:
            while True:
                if self.queue[0] == ticket:
                    try:
                        found = await records.allocate(self.deps.db, build)
                    except RunnerError:
                        raise OperationFailed(
                            "timeout",
                            retryable=True,
                            message="This scope got a dedicated Mac meanwhile; request again.",
                        ) from None
                    if found is not None:
                        return found
                place = (self.queue.index(ticket) + 1, await self._wait_reason())
                if place != announced:
                    await self._emit_state(waiting, "waiting", None, reason=place[1], position=place[0])
                    announced = place
                if self.deps.now() >= deadline:
                    await self._emit_state(waiting, "released", None, reason="timeout")
                    raise OperationFailed("timeout", retryable=True, message=TIMEOUT)
                await self.deps.sleep(QUEUE_POLL)
        finally:
            self.queue.remove(ticket)  # a time-out, a cancelled operation or a failing check never blocks the queue

    async def _wait_reason(self) -> str:
        counts = await records.stock(self.deps.db)
        if counts["erasing"] + counts["setup"] > 0:
            return "erasing"
        if counts["assigned"] + counts["free"] == 0:
            return "no_stock"
        return "all_assigned"

    async def _prepare(self, box: Box, mac: Mac, started: datetime) -> dict[str, Any]:
        """Create the allocation's administrator on the booked box; a box that cannot be prepared is erased."""
        try:
            await self.deps.control.add_account(box, mac.account)
        except (RunnerError, OSError) as error:
            self.deps.log(f"runner.mac prepare_failed mac_id={mac.id} box={box.name} error={_code(error)}")
            await self.end(mac, reason=PREPARE_FAILED_REASON)
            raise OperationFailed("upstream_error", retryable=True, message=PREPARE_FAILED) from None
        await self._emit_state(mac, "assigned", box)
        self.deps.log(f"runner.mac assigned mac_id={mac.id} box={box.name} task_id={mac.task_id}")
        return self._result(box, mac, created=True, started=started)

    def _result(self, box: Box, mac: Mac, *, created: bool, started: datetime) -> dict[str, Any]:
        return {
            "mac_id": mac.id,
            "state": "assigned",
            "scope": mac.scope,
            "box": box.name,
            "model": box.model,
            "chip": box.chip,
            "cpus": box.cpus,
            "memory_gib": box.memory_gib,
            "disk_gib": box.disk_gib,
            "account": mac.account,
            "until": iso(mac.until),
            "created": created,
            "ready_ms": max(0, int((self.deps.now() - started).total_seconds() * 1000)),
        }

    async def release(
        self, session: LocalSession, params: Mapping[str, Any], *, order: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        if order is not None:
            # ADR-1106: the holder lets the booked Mac go; the booking goes on until its end (the hub decided it)
            booked = await records.for_booking(self.deps.db, str(order["booking_id"]))
            if booked is None or booked.holder_session_id != session.id:
                return {"released": False}
            await self._unhold(booked, reason="released")
            return {"released": True, "mac_id": booked.id}
        scope = "session" if session.parent_id is not None else str(params.get("scope", "task"))
        own = session.id if scope == "session" else None
        mac = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=own)
        if mac is None:
            return {"released": False}
        await self.end(mac, reason="released")
        return {"released": True, "mac_id": mac.id}

    async def end(self, mac: Mac, *, reason: str) -> None:
        """Release the Mac and start the erase of its box. Shielded: a cancelled caller never leaves it half done."""
        await asyncio.shield(asyncio.ensure_future(self._end(mac, reason=reason)))

    async def _end(self, mac: Mac, *, reason: str) -> None:
        async with self._lock(mac.id):
            current = await records.mac(self.deps.db, mac.id)
            if current is None or current.state == "released":
                return
            await records.set_mac(self.deps.db, mac.id, state="releasing")
            box = await records.box(self.deps.db, current.box_id)
            assert box is not None  # the foreign key
            await self._settle_runs(box, current, at_teardown=True)
            await records.set_mac(
                self.deps.db, mac.id, state="released", released_at=self.deps.now(), release_reason=reason
            )
            told = "failed" if reason == PREPARE_FAILED_REASON else reason  # the events know no reason of their own
            await self._emit_state(current, "released", box, reason=told)
            self.last_call.pop(mac.id, None)
            self.lost.pop(mac.id, None)  # its runs left `self.runs` when they were settled above
            await self._start_erase(box, mac.id, expect=("assigned",))
        self.deps.log(f"runner.mac released mac_id={mac.id} box={box.name} reason={reason}")

    # -- erase and verification --------------------------------------------------------------------------------

    async def _method(self, box: Box) -> str:
        """The method of the box's running erase (the DFU restore may have taken over), else its own."""
        row = await records.open_erase(self.deps.db, box.id)
        return box.erase_method if row is None else str(row["method"])

    async def _start_erase(
        self, box: Box, mac_id: str | None, *, expect: tuple[str, ...], method: str | None = None
    ) -> None:
        """Mark the box `erasing` only while it is still in one of the `expect` states, then start its eraser. The
        state the caller read may be stale: an operator command runs beside the daemon, whose `records.allocate`
        can book a free box meanwhile. A box that left `expect` raises `mac_box_busy` before any erase is recorded
        or started, so a held box is never wiped (ADR-325 section 6). An erase still open for the box (a box in
        `setup` waits for its host key's confirmation or a click) continues under the new method, its commands of the
        old one and its source's confirmation dropped (`records.set_erase_method`), as the restore of an `erasing` box
        does: only the source of the erase that starts now confirms it."""
        way = method or box.erase_method
        now = self.deps.now()
        marked = await records.set_box(
            self.deps.db, box.id, expect=expect, state="erasing", state_since=now, problem=None
        )
        if marked is None:
            current = await records.box(self.deps.db, box.id)
            assert current is not None  # a box is never deleted, only retired
            raise RunnerError("mac_box_busy", current.state)
        await records.erase_started(self.deps.db, box.id, mac_id, way, now)
        await records.set_erase_method(self.deps.db, box.id, way)
        status = await self._begin(box, way)
        if status.state == "failed":
            if not await self._fall_back(box, way, status.detail or "erase could not start"):
                await self._fail(box, status.detail or "erase could not start")
            return
        self.deps.log(f"runner.mac erase_started box={box.name} method={way}")

    async def _begin(self, box: Box, way: str) -> Status:
        try:
            return await self.deps.erasers[way].start(box)
        except Exception as error:  # an eraser that breaks must leave the box out of the stock, never free
            return Status("failed", f"erase could not start ({type(error).__name__})")

    async def _fall_back(self, box: Box, way: str, problem: str) -> bool:
        """The emergency path (ADR-325 section 6b): a failed MDM erase of a box cabled for DFU becomes a DFU restore
        from the controller. False when there is none (the caller fails the box)."""
        if way != "mdm" or box.ecid is None or "restore" not in self.deps.erasers:
            return False
        await records.set_erase_method(self.deps.db, box.id, "restore")
        status = await self._begin(box, "restore")
        if status.state == "failed":
            await self._fail(box, f"{problem}; DFU restore: {status.detail}")
            return True
        self.deps.log(f"runner.mac erase_fallback box={box.name} method=restore")
        return True

    async def _fail(self, box: Box, problem: str) -> None:
        now = self.deps.now()
        await records.set_box(self.deps.db, box.id, state="failed", state_since=now, problem=problem[:500])
        await records.erase_ended(self.deps.db, box.id, "failed", now)
        self.deps.log(f"runner.mac erase_failed box={box.name}")

    async def erase_pass(self) -> None:
        """Advance every erase (module docstring). A done erase is verified without a confirmed host key, so it never
        frees a box: a new key waits in `setup` for the operator's `agent-runner mac ready`, an unchanged one fails."""
        for box in await records.boxes(self.deps.db, "erasing"):
            way = await self._method(box)
            try:
                status = await self.deps.erasers[way].status(box)
            except Exception as error:  # a status that cannot be read is asked again next round
                self.deps.log(f"runner.mac erase_status_failed box={box.name} error={type(error).__name__}")
                continue
            if status.confirmed:
                await records.erase_confirmed(self.deps.db, box.id, self.deps.now())
            if status.state == "failed":
                if not await self._fall_back(box, way, status.detail or "erase failed"):
                    await self._fail(box, status.detail or "erase failed")
            elif status.state == "setup":
                problem = status.detail or SET_UP.format(name=box.name)
                await records.set_box(self.deps.db, box.id, state="setup", state_since=self.deps.now(), problem=problem)
                self.deps.log(f"runner.mac setup_needed box={box.name}")
                await self._offer_screen(box, problem)
            elif status.state == "done":
                await self.verify(box)

    async def _offer_screen(self, box: Box, problem: str) -> None:
        """A click is needed in Setup Assistant: offer the box's screen to the person responsible for the stock
        (ADR-325 section 6a, through the VNC block of ADR-106; `Deps.offer_screen`)."""
        try:
            await self.deps.offer_screen(box, problem)
        except Exception as error:  # the box stays in `setup` with its reason; the log keeps the fact
            self.deps.log(f"runner.mac screen_offer_failed box={box.name} error={type(error).__name__}")

    async def restore(self, name: str) -> Box:
        """The DFU restore from the controller (the emergency path, ADR-325 section 6b): for a box that is not
        assigned - also one whose erase is running or failed, or that does not start any more."""
        box = await records.box_named(self.deps.db, name)
        if box is None:
            raise RunnerError("mac_box_unknown", name)
        if box.state in ("assigned", "retired"):
            raise RunnerError("mac_box_busy", box.state)
        if box.ecid is None or "restore" not in self.deps.erasers:
            raise RunnerError("mac_restore_unavailable", name)
        if box.state == "erasing":
            await records.set_erase_method(self.deps.db, box.id, "restore")
            status = await self._begin(box, "restore")
            if status.state == "failed":
                await self._fail(box, f"DFU restore: {status.detail}")
        else:
            await self._start_erase(box, None, expect=UNASSIGNED, method="restore")
        found = await records.box(self.deps.db, box.id)
        assert found is not None
        self.deps.log(f"runner.mac restore_requested box={name}")
        return found

    async def verify(self, box: Box, confirmed: str | None = None) -> bool:
        """Free the box only when its new installation is proven (ADR-325 section 7); else it is `failed`, or `setup`
        while a new host key waits for its confirmation. The host key is pinned only when it is the box's stored key
        or matches `confirmed`, the fingerprint the operator read on the box itself (`agent-runner mac ready`)."""
        try:
            host_key = await self.deps.control.host_key(box)
        except (RunnerError, OSError) as error:
            await self._fail(box, f"not reachable after the erase ({_code(error)})")
            return False
        if confirmed is not None:
            if fingerprint(host_key) != confirmed:
                await self._fail(box, "host key does not match the confirmed fingerprint")
                return False
        elif host_key != box.host_key:
            await self._await_confirmation(box)
            return False
        try:
            probe = await self.deps.control.probe(box, host_key)
        except (RunnerError, OSError) as error:
            await self._fail(box, f"not reachable after the erase ({_code(error)})")
            return False
        problems: list[str] = []
        if box.host_key is not None and host_key == box.host_key:
            problems.append("host key unchanged")
        if box.generation is not None and probe.generation == box.generation:
            problems.append("generation unchanged")
        left = [name for name in probe.accounts if name != CONTROL_USER]
        if left:
            problems.append("accounts left: " + ",".join(left))
        if probe.workspace:
            problems.append("/workspace left")
        if not probe.helper:
            problems.append("helper missing")
        if not probe.screen_local:
            problems.append("screen sharing not on loopback only")
        if problems:
            await self._fail(box, "; ".join(problems))
            return False
        now = self.deps.now()
        await records.set_box(
            self.deps.db,
            box.id,
            state="free",
            state_since=now,
            host_key=host_key,
            generation=probe.generation,
            problem=None,
        )
        seconds = await records.erase_ended(self.deps.db, box.id, "erased", now)
        self.deps.log(f"runner.mac erased box={box.name} seconds={'-' if seconds is None else seconds}")
        return True

    async def _await_confirmation(self, box: Box) -> None:
        """A host key the runner has not pinned before: the box waits in `setup` until the operator confirms the
        key's fingerprint read on the box itself; its screen is offered for that (ADR-325 section 7). The erase stays
        open until `verify` records its outcome."""
        problem = SET_UP.format(name=box.name)
        await records.set_box(self.deps.db, box.id, state="setup", state_since=self.deps.now(), problem=problem)
        self.deps.log(f"runner.mac host_key_unconfirmed box={box.name}")
        await self._offer_screen(box, problem)

    async def _ask_mdm(self, box: Box) -> Status | None:
        """An MDM erase that waited for a click in Setup Assistant: the MDM confirms the erase only once it sees the
        box enroll again, which the click allows. Ask it again and record its confirmation; None when the box has no
        such erase (none open, already confirmed, or a DFU restore, which confirmed its erase when it ended). A status
        that cannot be read fails the caller."""
        row = await records.open_erase(self.deps.db, box.id)
        if row is None or row["confirmed_at"] is not None or row["method"] != "mdm":
            return None
        status = await self.deps.erasers["mdm"].status(box)
        if status.confirmed:
            await records.erase_confirmed(self.deps.db, box.id, self.deps.now())
        return status

    async def ready(self, name: str, confirmed: str) -> Box:
        """The operator finished the set-up of a box (a new box, a restore, a failed one checked) and read the
        fingerprint of its host key on the box itself (`confirmed`): verify it. A box that a task used is verified
        only after an erase its source confirmed since that use (ADR-325 section 7); the box's own answers never stand
        in for it, so without one it keeps its state with the reason. A box in `setup` on an MDM erase: what the MDM
        answers now decides - not confirmed yet (its answer becomes the problem), confirmed with any other answer than
        `done` (back to `erasing`: the erase pass takes that answer as from any erase - a pending agent package is
        finished and the new host key waits in `setup` again for the operator's confirmation, a failed one falls back
        to the DFU restore or fails the box), or confirmed and done."""
        box = await records.box_named(self.deps.db, name)
        if box is None:
            raise RunnerError("mac_box_unknown", name)
        if box.state not in ("setup", "failed"):
            raise RunnerError("mac_box_busy", box.state)
        asked = await self._ask_mdm(box) if box.state == "setup" else None
        if asked is not None and not asked.confirmed:
            problem = f"the MDM has not confirmed the erase yet: {asked.detail or asked.state}"
            await records.set_box(self.deps.db, box.id, expect=("setup",), problem=problem[:500])
            self.deps.log(f"runner.mac ready_refused box={name}")
        elif asked is not None and asked.state != "done":
            await records.set_box(
                self.deps.db, box.id, expect=("setup",), state="erasing", state_since=self.deps.now(), problem=None
            )
            self.deps.log(f"runner.mac erase_continued box={name}")
        elif await records.erased_since_use(self.deps.db, box.id):
            await self.verify(box, confirmed)
        else:
            problem = f"no erase confirmed by its source since the last task: run agent-runner mac erase {name}"
            await records.set_box(self.deps.db, box.id, expect=(box.state,), problem=problem)
            self.deps.log(f"runner.mac ready_refused box={name}")
        found = await records.box(self.deps.db, box.id)
        assert found is not None
        return found

    async def erase(self, name: str) -> Box:
        """Erase a box that is not assigned (the operator's `mac erase`)."""
        box = await records.box_named(self.deps.db, name)
        if box is None:
            raise RunnerError("mac_box_unknown", name)
        if box.state not in UNASSIGNED:
            raise RunnerError("mac_box_busy", box.state)
        await self._start_erase(box, None, expect=UNASSIGNED)
        found = await records.box(self.deps.db, box.id)
        assert found is not None
        return found

    async def retire(self, name: str) -> Box:
        """Take a box out of the stock (only while no task holds it)."""
        box = await records.box_named(self.deps.db, name)
        if box is None:
            raise RunnerError("mac_box_unknown", name)
        retired = await records.set_box(
            self.deps.db, box.id, expect=("setup", "free", "failed"), state="retired", state_since=self.deps.now()
        )
        if retired is None:
            raise RunnerError("mac_box_busy", box.state)
        return retired

    # -- lifetime ----------------------------------------------------------------------------------------------

    async def idle_pass(self) -> list[str]:
        """Release Macs that expired, are idle, lost their box or whose organization ran out of credit."""
        ended: list[str] = []
        settings = self.deps.settings
        for mac in await records.live(self.deps.db, "assigned"):
            now = self.deps.now()
            reason: str | None = None
            paid = mac.minimum_until is not None and now < mac.minimum_until
            if self.deps.exhausted(mac.org_id) and not paid:
                reason = "credit_exhausted"
            elif now >= mac.until:
                reason = "expired"
            elif mac.booked:
                # ADR-1106: a booking is not ended by idleness; only its end (`until`) or a lost box ends it
                reason = await self._lost(mac, now)
            else:
                box = await records.box(self.deps.db, mac.box_id)
                assert box is not None
                try:
                    await self._settle_runs(box, mac, at_teardown=False)
                    running = [job for job in await self._jobs(box) if job["state"] == "running"]
                except (WorkVmError, MacError, OSError):
                    first = self.lost.setdefault(mac.id, now)
                    if now - first >= timedelta(seconds=settings.lost_seconds):
                        reason = "failed"
                else:
                    self.lost.pop(mac.id, None)
                    last = max(mac.last_used_at, self.last_call.get(mac.id, mac.last_used_at))
                    if not running and now - last >= timedelta(seconds=settings.idle_seconds):
                        reason = "idle"
            if reason is not None:
                await self.end(mac, reason=reason)
                ended.append(mac.id)
        return ended

    async def _lost(self, mac: Mac, now: datetime) -> str | None:
        """`failed` for a booked Mac whose box did not answer for `lost_seconds`, else None (its runs are settled)."""
        box = await records.box(self.deps.db, mac.box_id)
        assert box is not None
        try:
            await self._settle_runs(box, mac, at_teardown=False)
            await self._jobs(box)
        except (WorkVmError, MacError, OSError):
            first = self.lost.setdefault(mac.id, now)
            return "failed" if now - first >= timedelta(seconds=self.deps.settings.lost_seconds) else None
        self.lost.pop(mac.id, None)
        return None

    async def session_ended(self, session: LocalSession, *, reason: str = "session_ended") -> None:
        """Its session Mac goes; the task Mac goes when no other session of the task is active. A booked Mac the
        session held stays with the workgroup's booking, without a holder (ADR-1106)."""
        held = await records.held_by(self.deps.db, session.id)
        if held is not None:
            await self._unhold(held, reason=reason)
        own = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=session.id)
        if own is not None:
            await self.end(own, reason=reason)
        task_mac = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=None)
        if (
            task_mac is not None
            and await workvm_records.active_sessions(self.deps.db, session.task_id, except_id=session.id) == 0
        ):
            await self.end(task_mac, reason=reason)

    async def close_task(self, task_id: str) -> list[str]:
        """Every Mac of a closed task goes at once (`task_closed`); a booked Mac belongs to the workgroup and only
        loses its holder when the holder's task closed (ADR-1106)."""
        ended: list[str] = []
        for mac in await records.live(self.deps.db):
            if mac.booked:
                if mac.holder_task_id == task_id:
                    await self._unhold(mac, reason="task_closed")
            elif mac.task_id == task_id:
                await self.end(mac, reason="task_closed")
                ended.append(mac.id)
        return ended

    async def reconcile(self) -> None:
        """After a restart (module docstring); a booked Mac whose holder is no longer active loses its holder only."""
        for mac in await records.live(self.deps.db):
            if mac.state == "releasing":
                await self.end(mac, reason="failed")
            elif mac.booked:
                holder = mac.holder_session_id
                if holder is not None and not await records.session_active(self.deps.db, holder):
                    await self._unhold(mac, reason="session_ended")
            elif not await self._held(mac):
                await self.end(mac, reason="session_ended")
        for box in await records.boxes(self.deps.db, "assigned"):
            if await records.holder(self.deps.db, box.id) is None:
                await self._start_erase(box, None, expect=("assigned",))

    async def _held(self, mac: Mac) -> bool:
        """A session Mac's session, or a session of a task Mac's task, is still active on this device."""
        if mac.scope == "session":
            return await records.session_active(self.deps.db, str(mac.session_id))
        return await records.task_active(self.deps.db, mac.task_id)

    # -- events ------------------------------------------------------------------------------------------------

    async def _emit_state(
        self,
        mac: Mac,
        state: str,
        box: Box | None,
        *,
        reason: str | None = None,
        position: int | None = None,
    ) -> None:
        now = self.deps.now()
        ended = now if state == "released" else None
        runtime = 0 if ended is None or box is None else max(0, int((ended - mac.created_at).total_seconds() * 1000))
        body = {
            "mac_id": mac.id,
            "state": state,
            "scope": mac.scope,
            "purpose": mac.purpose,
            "box": None if box is None else box.name,
            "model": None if box is None else box.model,
            "chip": None if box is None else box.chip,
            "position": position,
            "reason": reason,
            "until": None if state == "waiting" else iso(mac.until),
            "started_at": iso(mac.created_at),
            "ended_at": None if ended is None else iso(ended),
            "runtime_ms": runtime,
        }
        task = mac.holder_task_id or mac.task_id
        session = mac.holder_session_id or mac.session_id or mac.requested_by
        await self._emit(Identity(mac.org_id, mac.wg_id, task, session), body)

    async def _emit(self, identity: Identity, body: Mapping[str, Any], kind: str = "mac.state") -> None:
        try:
            await self.deps.emit(identity, kind, body)
        except Exception as error:  # an event that cannot be written must not break the Mac; the log keeps the fact
            self.deps.log(f"runner.mac event_failed kind={kind} error={type(error).__name__}")

    async def _record(
        self, box: Box, job_id: str, view: JobView, *, state: str | None = None, initial: bool = False
    ) -> None:
        """The `workvm.run` record of a job (the work VM's rule: at its start and once final; the final record of a
        long output names its log, kept on the Mac while it is assigned - the hub stores no full log, ADR-080 addendum
        of 2026-12-12)."""
        run = self.runs.get(job_id)
        final = (state or view.state) != "running"
        if run is None or (not final and not initial):
            return
        log = None
        if final:
            del self.runs[job_id]
            if view.output_bytes > RUN_OUTPUT_LIMIT:
                log = {"bytes": view.output_bytes, "kept": ON_MACHINE}
        await self._write_run(run, job_id, view, state=state, final=final, log=log)

    async def _write_run(
        self,
        run: Run,
        job_id: str,
        view: JobView,
        *,
        state: str | None,
        final: bool,
        log: dict[str, Any] | None = None,
    ) -> None:
        # no output and only the program name with the command's size, SHA-256 and line count
        # (`operations.contentfree`, owner decision of 2026-12-12)
        body: dict[str, Any] = {
            "workvm_id": run.workvm_id,
            "job_id": job_id,
            "kind": run.kind,
            **contentfree.run_command(run.command),
            "state": state or view.state,
            "exit_code": view.exit_code,
            "started_at": iso(run.started_at),
            "ended_at": iso(self.deps.now()) if final else None,
            "duration_ms": view.duration_ms,
            "output_bytes": view.output_bytes,
        }
        if log is not None:
            body["log"] = log
        await self._emit(run.identity, body, kind="workvm.run")

    async def _settle_runs(self, box: Box, mac: Mac, *, at_teardown: bool) -> None:
        """Record the final state of the open runs of the Mac; at teardown a still running job is `lost`."""
        for job_id in [job_id for job_id, run in self.runs.items() if run.workvm_id == mac.id]:
            try:
                view = await self._wait(box, {"job_id": job_id, "wait_seconds": 0, "limit": RUN_OUTPUT_LIMIT})
            except (WorkVmError, MacError, OSError):
                if not at_teardown:
                    raise
                view = JobView(job_id, "", "running", None, "", 0, 0, 0)
            if view.state == "running" and at_teardown:
                await self._record(box, job_id, view, state="lost")
            elif view.state != "running":
                await self._record(box, job_id, view)

    # -- tool calls --------------------------------------------------------------------------------------------

    async def call(self, env: Any, session: LocalSession, tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """The result of one tool call with `target: "mac"` (raises `CallFailed` for a tool error). Vault items reach
        only work and test VMs (ADR-904 stage S1c): a dedicated Mac runs no job helper that masks them (`NO_VAULT`)."""
        if tool == "workvm_status":
            found = await self.status(session)
            booked = found["mac"] is not None and found["mac"]["scope"] == BOOKED
            if booked and not await guest_features.current_guest(
                self.deps.db, session.vm_id, guest_features.MAC_BOOKING
            ):
                # a guest before ADR-1106 knows no scope `workgroup` and would refuse the whole answer
                found = {**found, "mac": {**found["mac"], "scope": "task"}}
            return found
        if arguments.get("vault"):
            raise CallFailed("params_invalid", NO_VAULT)
        if arguments.get("ssh_keys"):
            raise CallFailed("params_invalid", NO_SSH)
        mac = await self.mac_of(session)
        if mac is None:
            raise CallFailed("not_found", NO_MAC)
        if mac.state != "assigned":
            raise CallFailed("unavailable", RELEASING)
        box = await records.box(self.deps.db, mac.box_id)
        assert box is not None
        self.last_call[mac.id] = self.deps.now()
        begun = time.monotonic()
        try:
            if tool == "workvm_exec":
                return await self._exec(env, box, mac, session, arguments, begun=begun)
            if tool == "workvm_output":
                wait = remaining(float(arguments.get("wait_seconds", 30)), begun, ANSWER_RESERVE)
                view = await self._wait(box, {**arguments, "wait_seconds": wait})
                await self._record(box, view.job_id, view)
                return view.result()
            if tool == "workvm_kill":
                return await self._kill(box, arguments)
            return await self._sync(env, box, mac, session, arguments)
        except WorkVmError as error:
            if error.code == "workvm_job_unknown":
                raise CallFailed("not_found", "There is no job with this job_id on the dedicated Mac.") from None
            raise CallFailed("unavailable", UNREADY) from None
        except (MacError, OSError):
            raise CallFailed("unavailable", UNREADY) from None

    async def mac_of(self, session: LocalSession) -> Mac | None:
        """The booked Mac the session holds (ADR-1106); else a subagent works only on its own session Mac, a main
        session on its own, else the task's."""
        held = await records.held_by(self.deps.db, session.id)
        if held is not None:
            return held
        own = await records.for_scope(self.deps.db, task_id=session.task_id, session_id=session.id)
        if own is not None or session.parent_id is not None:
            return own
        return await records.for_scope(self.deps.db, task_id=session.task_id, session_id=None)

    async def status(self, session: LocalSession) -> dict[str, Any]:
        mac = await self.mac_of(session)
        if mac is None:
            return {"mac": None, "jobs": []}
        box = await records.box(self.deps.db, mac.box_id)
        assert box is not None
        found: list[dict[str, Any]] = []
        if mac.state == "assigned":
            try:
                found = [{**job, "started_at": iso(_from_ms(job["started_at"]))} for job in await self._jobs(box)]
            except (WorkVmError, MacError, OSError):
                found = []
        last = max(mac.last_used_at, self.last_call.get(mac.id, mac.last_used_at))
        return {
            "mac": {
                "mac_id": mac.id,
                "state": mac.state,
                "scope": mac.scope,
                "box": box.name,
                "model": box.model,
                "chip": box.chip,
                "cpus": box.cpus,
                "memory_gib": box.memory_gib,
                "disk_gib": box.disk_gib,
                "account": mac.account,
                "purpose": mac.purpose,
                "until": iso(mac.until),
                "created_at": iso(mac.created_at),
                "last_used_at": iso(last),
            },
            "jobs": found,
        }

    def _started(self, mac: Mac, session: LocalSession, job_id: str, command: str) -> None:
        self.runs[job_id] = Run(
            identity=Identity(session.org_id, session.wg_id, session.task_id, session.id),
            workvm_id=mac.id,
            kind="exec",
            command=command,
            started_at=self.deps.now(),
        )

    async def _exec(
        self, env: Any, box: Box, mac: Mac, session: LocalSession, arguments: Mapping[str, Any], *, begun: float
    ) -> dict[str, Any]:
        synced: dict[str, int] | None = None
        if arguments.get("sync", "to_vm") == "to_vm":
            pushed = await self.push(env, box, mac, session, ".")
            synced = {"files": pushed["files"], "bytes": pushed["bytes"], "deleted": pushed["deleted"]}
        command = str(arguments["command"])
        job_id = jobs.new_job_id()
        shell = self.deps.shell_for(box)
        started = await shell(
            jobs.start_argv(job_id, str(arguments.get("cwd", WORKSPACE)), arguments.get("timeout_seconds")),
            stdin=jobs.start_input(command, arguments.get("env", []), arguments.get("stdin")),
            timeout=30.0,
            limit=jobs.HEADER_LIMIT,
        )
        if started.returncode != 0:
            raise WorkVmError("workvm_answer_invalid")
        self._started(mac, session, job_id, command)
        await self._record(box, job_id, JobView(job_id, command, "running", None, "", 0, 0, 0), initial=True)
        wait = remaining(float(arguments.get("wait_seconds", 30)), begun, ANSWER_RESERVE)
        view = await self._wait(box, {"job_id": job_id, "wait_seconds": wait}, command)
        await self._record(box, job_id, view)
        result = view.result()
        if synced is not None:
            result["synced"] = synced
        return result

    async def _wait(self, box: Box, arguments: Mapping[str, Any], command: str | None = None) -> JobView:
        job_id = str(arguments["job_id"])
        limit = int(arguments.get("limit", jobs.OUTPUT_LIMIT))
        wait = float(arguments.get("wait_seconds", 30 if command is None else 0))
        result = await self.deps.shell_for(box)(
            jobs.wait_argv(job_id, arguments.get("offset"), limit, wait),
            stdin=None,
            timeout=wait + CALL_MARGIN,
            limit=jobs.HEADER_LIMIT + limit + 1,
        )
        label = command if command is not None else await self._label(box, job_id)
        return jobs.parse_wait(result, job_id=job_id, command=label, limit=limit)

    async def _label(self, box: Box, job_id: str) -> str:
        run = self.runs.get(job_id)
        if run is not None:
            return run.command
        for job in await self._jobs(box):
            if job["job_id"] == job_id:
                return str(job["command"])
        return ""

    async def _kill(self, box: Box, arguments: Mapping[str, Any]) -> dict[str, Any]:
        job_id = str(arguments["job_id"])
        await self.deps.shell_for(box)(
            jobs.kill_argv(job_id, str(arguments.get("signal", "TERM"))), stdin=None, timeout=10.0, limit=4096
        )
        view = await self._wait(box, {"job_id": job_id, "wait_seconds": 2})
        await self._record(box, job_id, view)
        return view.result()

    async def _jobs(self, box: Box) -> list[dict[str, Any]]:
        shell = self.deps.shell_for(box)
        return jobs.parse_list(await shell(jobs.list_argv(), stdin=None, timeout=10.0, limit=jobs.LIST_LIMIT))

    # -- workspace mirror --------------------------------------------------------------------------------------

    async def push(self, env: Any, box: Box, mac: Mac, session: LocalSession, root: str) -> dict[str, int]:
        """Mirror the changed files of the workspace (`root` below it) into `/workspace` of the Mac."""
        async with bulkio.scratch_dir(self.deps.scratch, session.task_id) as scratch:
            exported = Path(scratch) / "export.tar"
            await export_directory(env, session, root, exported)
            plan = sync.plan_push(
                await records.mirror(self.deps.db, mac.id, session.id, root), sync.read_export(exported)
            )
            files, size = len(plan.changed), 0
            if plan.changed or plan.deleted:
                packed = Path(scratch) / "push.tar"
                # names relative to ROOT: the helper applies below /workspace/ROOT (HOT-60, no doubled `path`)
                files, size = sync.write_push_tar(exported, plan, packed, "")
                applied = await self.deps.shell_for(box)(
                    ["sudo", "-n", jobs.HELPER, "apply", root], stdin=packed, timeout=SYNC_TIMEOUT, limit=4096
                )
                if applied.returncode != 0:
                    raise WorkVmError("workvm_sync_failed")
            await records.set_mirror(self.deps.db, mac.id, session.id, root, manifest=plan.manifest, at=self.deps.now())
        return {"files": files, "bytes": size, "deleted": len(plan.deleted)}

    async def _sync(
        self, env: Any, box: Box, mac: Mac, session: LocalSession, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        direction = str(arguments["direction"])
        path = arguments.get("path")
        if direction == "to_vm":
            pushed = await self.push(env, box, mac, session, str(path) if path is not None else ".")
            return {"direction": direction, "path": path, **pushed, "skipped": 0}
        if path is None:
            raise CallFailed("params_invalid", "from_vm needs path: a directory of the workspace.")
        root = str(path)
        async with bulkio.scratch_dir(self.deps.scratch, session.task_id) as scratch:
            packed, workspace, merged = (Path(scratch) / name for name in ("mac.tar", "ws.tar", "merged.tar"))
            result = await self.deps.shell_for(box)(
                ["sudo", "-n", jobs.HELPER, "pack", root],
                stdin=None,
                timeout=SYNC_TIMEOUT,
                limit=SYNC_LIMIT,
                out=packed,
            )
            if result.returncode != 0 or result.truncated:
                raise WorkVmError("workvm_sync_failed")
            await export_for_merge(env, session, root, workspace)
            mirrored = await records.mirror(self.deps.db, mac.id, session.id, ".")
            outcome = sync.merge_from_vm(workspace, packed, None if mirrored is None else below(mirrored, root), merged)
            await import_directory(env, session, root, merged)
        return {
            "direction": direction,
            "path": root,
            "files": outcome.files,
            "bytes": outcome.bytes,
            "deleted": outcome.deleted,
            "skipped": outcome.skipped,
        }


def _from_ms(milliseconds: int) -> datetime:
    from datetime import UTC  # noqa: PLC0415

    return datetime.fromtimestamp(milliseconds / 1000, UTC)


def _code(error: BaseException) -> str:
    return error.code if isinstance(error, RunnerError) else type(error).__name__
