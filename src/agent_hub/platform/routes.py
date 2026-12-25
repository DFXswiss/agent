"""Routes of the platform area (03-api.md sections 4.1 to 4.3).

- `POST /v1/platform/log` (root): append root-signed entries (`agent_hub.platform.log`); after commit the hint
  `decertified` to every newly decertified device and the signal `device.decertified`;
- `GET /v1/platform/log` (browser, `user`): `?after=&limit=` gives entries ascending, `head` and `next_after`;
- `GET /v1/platform/enrollments` (root): verified pending enrollments and the platform log (at most
  `paging.CAP_LARGE` entries with `truncated: true` when cut, or one page `?after=&limit=` with `next_after`,
  ADR-086 section 2);
- `GET /v1/platform/waiting` (root): workgroups whose tasks wait for a device the operator must provide
  (`agent_hub.scheduler.waiting`, ADR-075 section 7; at most `WAITING_MAX` workgroups, `truncated: true` when cut);
- `POST /v1/platform/invites`, `GET /v1/platform/invites` (optional `before`/`limit`), `POST
  /v1/platform/invites/{id}/revoke` (browser, `platform:inviter`): platform invitations (`agent_hub.platform.invites`);
- `GET /v1/platform/fleet` (browser, `platform:admin`): every device and VM of the platform with operational data
  only (`agent_hub.platform.fleet`), and the hub's own starts (`hub_starts`, `agent_hub.health.restarts`); the answer
  is built outside the request and handed out while none of the tables it reads changed, and to the readers that come
  together (`fleet_for`), the right checked per request;
- `PUT /v1/platform/devices/{device}/pause` (browser, `platform:operator`): close a device for new sessions or open it
  again (`agent_hub.platform.pause`); after an opening that changed the device the signal `device.pause`, which
  re-runs the scheduler for its workgroups' waiting sessions (`agent_hub.scheduler.signals`);
- `PUT /v1/platform/devices/{device}/vm-class` (browser, `platform:operator`): the class of a device, M6 or M5
  (`agent_hub.platform.vm_class`); after a change the same signal `device.pause`, so waiting sessions follow the class;
- `POST /v1/platform/devices/{device}/retire` (browser, `platform:operator`, feature `device_retirement`): retire a
  device that will not return (`agent_hub.platform.retire`, ADR-1006); after a retirement that changed the device the
  hint `decertified` to it and the signal `device.retired` (the device-failure sweep at once, then the scheduler);
- `POST /v1/invites/lookup` (anon): lookup of platform and org invitations (`agent_hub.invites.lookup`).

The request bodies are closed (`extra="forbid"`, strict types): an unknown field or a wrong type is
`400 request_invalid` with the pointers of the fields. Database work runs in a worker thread inside one transaction.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

from agent_hub import signals, vm_size
from agent_hub.agents import orchestrator
from agent_hub.agents.keys import key_id_of as agent_key_id
from agent_hub.agents.notify import account_change
from agent_hub.auth.fields import B64u64, Uuid7
from agent_hub.capacity import starts
from agent_hub.db.pool import transaction
from agent_hub.device import decisions
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.features import DEVICE_RETIREMENT
from agent_hub.health import restarts
from agent_hub.http import timing, writes
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.invites import lookup as invite_lookup
from agent_hub.notifications.rules import Notification, publish_rows_async
from agent_hub.orgs import logs as org_logs
from agent_hub.platform import enrollments, fleet, invites, pause, retire, vm_class
from agent_hub.platform import log as platform_log
from agent_hub.scheduler import waiting as scheduler_waiting
from agent_hub.sessions import work_cap
from agent_hub.stream.publish import Audience, close_keys, publish
from agent_hub.workgroups.routes import path_id

router = HubRouter()
LOG = logging.getLogger("agent_hub.platform")

INVITE_ID_PATTERN = r"^[A-Za-z0-9_-]{21}[AQgw]$"
KEY_PATTERN = r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$"
TIME_PATTERN = (
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
)
REASON_PATTERN = r"^[^\x00-\x1f\x7f]*[^\x00-\x20\x7f][^\x00-\x1f\x7f]*$"
"""One line with at least one character that is not a space (`common.json#/$defs/placement_pause_reason`)."""
Q_SEQ_PATTERN = r"^(0|[1-9][0-9]{0,15})$"
Q_LIMIT_LOG_PATTERN = r"^([1-9][0-9]{0,2}|1000)$"
DEFAULT_LOG_LIMIT = 200
MAX_LOG_ENTRIES = 1000


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AppendRequest(Closed):
    expected_seq: StrictInt = Field(ge=0, le=2**53 - 1)
    entries: list[Any] = Field(max_length=MAX_LOG_ENTRIES)


class CreateInviteRequest(Closed):
    """`hours` (the hub sets the expiry from its own clock) or, from clients before that, `expires_at`: exactly one."""

    invite_id: StrictStr = Field(pattern=INVITE_ID_PATTERN)
    pk_inv: StrictStr = Field(pattern=KEY_PATTERN)
    kind: Literal["user"]
    hours: StrictInt | None = Field(default=None, ge=1, le=invites.MAX_HOURS)
    expires_at: StrictStr | None = Field(default=None, pattern=TIME_PATTERN)


class EmptyRequest(Closed):
    pass


class PauseRequest(Closed):
    """`paused` true with the operator's `reason` (one line, 1 to `pause.REASON_MAX` characters, not only spaces),
    false without one (`agent_hub.platform.pause`)."""

    paused: bool
    reason: StrictStr | None = Field(default=None, min_length=1, max_length=pause.REASON_MAX, pattern=REASON_PATTERN)


class VmClassRequest(Closed):
    """The class of a device (`agent_hub.platform.vm_class`): a name of the form `agent_hub.vm_size.CLASS_FORMAT` that
    the catalogue holds (`agent_hub.vm_size.CLASSES`, ADR-1085 D16: a new class needs no code change)."""

    vm_class: StrictStr = Field(pattern=vm_size.CLASS_FORMAT.pattern)

    @field_validator("vm_class")
    @classmethod
    def _of_the_catalogue(cls, value: str) -> str:
        if not vm_size.is_class(value):
            raise ValueError("vm_class is no class of the catalogue")
        return value


class DecisionValueRequest(Closed):
    """A value of a decision of the devices (`agent_hub.device.decisions.set_value`, ADR-820): the field (a leaf of
    `decisions.LEAVES`), its value (null withdraws a kind default or a device override) and the scope - the platform,
    one device kind or one device."""

    field: StrictStr = Field(pattern=r"^[a-z][a-z0-9_]{0,31}(\.[a-z][a-z0-9_]{0,31})?$")
    value: StrictBool | StrictInt | StrictStr | None
    scope: Literal["platform", "kind", "device"]
    kind: Literal["platform", "org"] | None = None
    device_id: Uuid7 | None = None


class OperatorRootRequest(Closed):
    """Whether the runner account gets root in the guest VMs of the device; null: the kind default (off) applies."""

    guest_operator_root: StrictBool | None


class RetireRequest(Closed):
    """The operator's `reason` (the rule of the pause reason) and `confirm`, the path's device ID again
    (`agent_hub.platform.retire`)."""

    reason: StrictStr = Field(min_length=1, max_length=pause.REASON_MAX, pattern=REASON_PATTERN)
    confirm: Uuid7


class LookupRequest(Closed):
    invite_id: StrictStr = Field(pattern=INVITE_ID_PATTERN)
    lookup_sig: B64u64 | None = None


async def in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    """Run `work(connection)` in a worker thread inside one transaction."""

    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


def user_of(principal: Any) -> UUID:
    """The user ID of a browser session (the pipeline guarantees the kind)."""
    user: UUID = principal.principal_id
    return user


@router.post("/v1/platform/log", auth="root", right="root")
async def append_log(body: AppendRequest, context: Context) -> dict[str, Any]:
    now = context.clock()
    root = context.config.platform_root_key
    result = await in_transaction(
        context, lambda connection: platform_log.append(connection, root, body.expected_seq, body.entries, now)
    )
    # committed: the next reader of this process finds the state at the new head and verifies nothing (ADR-1300)
    org_logs.PLATFORM_LOGS.put(result.state)
    for device in result.decertified:
        try:  # after commit: a failing fan-out must not turn a stored append into an error (the CLI would retry)
            publish(Audience(kind="device", id=UUID(device)), "decertified", {})
        except Exception:
            LOG.error("platform log: the decertified hint could not be published", exc_info=True)
        signals.emit("device.decertified", device=UUID(device))
    for user, agent in result.revoked:
        close_keys(user, [agent_key_id(agent)])
    orchestrator.publish_hints(list(result.hints))
    await publish_rows_async(context, result.notices)
    return {"head": result.head.to_json()}


@router.get("/v1/platform/log", auth="browser", right="user", read_resource="platform.log")
async def get_log(
    context: Context,
    after: Annotated[str | None, Query(pattern=Q_SEQ_PATTERN)] = None,
    limit: Annotated[str | None, Query(pattern=Q_LIMIT_LOG_PATTERN)] = None,
) -> dict[str, Any]:
    start = -1 if after is None else int(after)
    count = DEFAULT_LOG_LIMIT if limit is None else int(limit)

    def read(connection: Any) -> dict[str, Any]:
        # head and entries from one snapshot: an append committed between the two reads must not show up beyond the
        # served head (the browser would refuse the page as a broken chain)
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        head = platform_log.stored_head(connection)
        if head is None:
            raise HubError("not_found")
        rows = platform_log.stored_entries(connection, start, count)
        last = rows[-1][0] if rows else None
        more = last is not None and last < head.seq
        return {
            "entries": [{"seq": seq, "entry": entry} for seq, entry in rows],
            "head": head.to_json(),
            "next_after": last if more else None,
        }

    return await in_transaction(context, read)


@router.get("/v1/platform/enrollments", auth="root", right="root", read_resource="platform.enrollments")
async def get_enrollments(
    context: Context,
    after: Annotated[str | None, Query(pattern=Q_SEQ_PATTERN)] = None,
    limit: Annotated[str | None, Query(pattern=Q_LIMIT_LOG_PATTERN)] = None,
) -> dict[str, Any]:
    root = context.config.platform_root_key
    paged = after is not None or limit is not None
    start = -1 if after is None else int(after)
    count = (DEFAULT_LOG_LIMIT if limit is None else int(limit)) if paged else paging.CAP_LARGE

    def read(connection: Any) -> dict[str, Any]:
        state = org_logs.platform_state(connection, root)
        rows, more = paging.cut(platform_log.stored_entries(connection, start, count + 1), count)
        if more and not paged:
            # an operator CLI older than the paging verifies and extends the whole log: a cut log would give it a wrong
            # head, so it gets a clear refusal instead (ADR-086 section 2, KOR-35)
            raise HubError("request_invalid", detail={"paging_required": True})
        answer: dict[str, Any] = {"enrollments": enrollments.pending(connection, state)}
        answer["log"] = [entry for _seq, entry in rows]
        if paged:
            answer["next_after"] = rows[-1][0] if more else None
        return answer

    return await in_transaction(context, read)


@router.get("/v1/platform/waiting", auth="root", right="root", read_resource="platform.waiting")
async def get_waiting(context: Context) -> dict[str, Any]:
    return await in_transaction(context, scheduler_waiting.waiting)


@router.post("/v1/platform/invites", auth="browser", right="platform:inviter")
async def create_invite(body: CreateInviteRequest, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    now = context.clock()
    user = user_of(principal)

    def work(connection: Any) -> tuple[list[Notification], str]:
        created = invites.create(
            connection,
            user,
            body.invite_id,
            pk_inv=body.pk_inv,
            expires_text=body.expires_at,
            hours=body.hours,
            now=now,
        )
        if not created.new:
            return [], created.expires_at
        # an agent created a platform invitation: the user is told (KOR-24)
        return account_change(connection, user, "invite_created", now, target="platform"), created.expires_at

    rows, expires_at = await in_transaction(context, work)
    await publish_rows_async(context, rows)
    return {"expires_at": expires_at}


@router.get("/v1/platform/invites", auth="browser", right="platform:inviter", read_resource="platform.invites")
async def list_invites(
    context: Context, principal: CurrentPrincipal, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    window = paging.window(before, limit, invites.MAX_LISTED)
    now = context.clock()
    user = user_of(principal)
    return await in_transaction(context, lambda c: invites.listing(c, user, now, window))


@router.post("/v1/platform/invites/{id}/revoke", auth="browser", right="platform:inviter")
async def revoke_invite(id: str, body: EmptyRequest, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    now = context.clock()
    user = user_of(principal)
    await in_transaction(context, lambda c: invites.revoke(c, user, id, now))
    return {}


FleetAnswer = tuple[bytes, list[dict[str, Any]]]
"""The shared answer of the fleet, encoded, and the org's own part of its CI checks (`fleet.ci_pulls_for`)."""
FLEET_KEPT_SECONDS = 1.0
"""How long, by the hub's clock and by the process's, the last finished answer is handed out (`_fleet_current`): the
answer's times (online, stale, the hub's starts) were computed at its start."""


@dataclass(frozen=True)
class KeptFleet:
    """A fleet answer built outside the request (`_fleet_build`): the hub's time it was computed for, the hub's starts
    it shows (from the memory of the process, no table), the answer, the number of its build (`_FleetState.started`),
    the hub's cap of the ordinary work VMs it was built with (from the hub's switches, no table), the process's
    monotonic time its build began (`agent_hub.http.writes`) and the number of changes of the tables it reads that its
    build read first (`fleet.changes`, -1: none read), so every change counted there is in the answer."""

    at: datetime
    starts: Any
    answer: FleetAnswer
    number: int = 0
    cap: int | None = None
    began: float = 0.0
    changes: int = -1


@dataclass
class _FleetState:
    """The fleet answers of one pool and event loop: the newest one built, the newest build that runs now and the
    monotonic time it began, how many builds were started (the number of the newest) and how many readers wait for an
    answer now."""

    kept: KeptFleet | None = None
    running: asyncio.Task[KeptFleet] | None = None
    started: int = 0
    running_began: float = 0.0
    readers: int = 0


_FLEET: weakref.WeakKeyDictionary[Any, dict[asyncio.AbstractEventLoop, _FleetState]] = weakref.WeakKeyDictionary()
"""The fleet answers per pool (the database they were read from) and event loop; a pool that is gone takes its answers
with it."""


def _fleet_state(context: HubContext, loop: asyncio.AbstractEventLoop) -> _FleetState:
    return _FLEET.setdefault(context.pool, {}).setdefault(loop, _FleetState())


async def _fleet_build(context: HubContext, state: _FleetState, number: int) -> KeptFleet:
    """Build `number` of the fleet's answer outside any request (its statements count under `task fleet_answer`,
    `_fleet_answer`): first the number of changes of the tables it reads (`fleet.changes`), then the answer; every
    statement sees what was committed when it starts, so the answer holds every change committed before the build began
    and every change that number counts; the newest answer built is kept for the readers that come next."""
    began = time.monotonic()
    changes = await in_transaction(context, fleet.changes)
    now = context.clock()
    starts = restarts.STATE.served(now)
    cap = _fleet_cap(context)
    built = KeptFleet(now, starts, await _fleet_answer(context, now, cap), number, cap, began, changes)
    if state.kept is None or state.kept.number < built.number:
        state.kept = built
    return built


def _fleet_ended(state: _FleetState, task: asyncio.Task[KeptFleet]) -> None:
    """Forget the build once it ended, unless a newer one took its place already; its failure reaches the readers that
    wait for it."""
    if state.running is task:
        state.running = None
    if not task.cancelled():
        task.exception()


def _fleet_cap(context: HubContext) -> int | None:
    """The hub's cap of the ordinary work VMs now (null while `work_vm_one_core` is off): the restriction a VM shows."""
    return work_cap.work_max_cpus(context.config.features)


def _fleet_current(kept: KeptFleet | None, now: datetime, cap: int | None = None) -> bool:
    """A kept answer is current when it is at most `FLEET_KEPT_SECONDS` old by the hub's clock and by the process's,
    shows the hub's starts of now and was built with the hub's cap of now (`cap`, `_fleet_cap`)."""
    return (
        kept is not None
        and abs((now - kept.at).total_seconds()) <= FLEET_KEPT_SECONDS
        and time.monotonic() - kept.began <= FLEET_KEPT_SECONDS
        and kept.starts == restarts.STATE.served(now)
        and kept.cap == cap
    )


def _fleet_unchanged(kept: KeptFleet | None, changes: int | None, now: datetime, cap: int | None) -> bool:
    """Whether a kept answer holds everything the reader may see: it is current (`_fleet_current`) and its build read
    at least the number of changes the reader read (`fleet.changes`, in its request, after its right): no table the
    answer reads changed since, whoever wrote it. Writes of other tables (the request's nonce, the read log, the audit)
    count nothing."""
    return kept is not None and changes is not None and kept.changes >= changes and _fleet_current(kept, now, cap)


def _fleet_shares(
    state: _FleetState, kept: KeptFleet | None, reader: str | None, now: datetime, cap: int | None
) -> bool:
    """Whether a reader gets the last finished answer at once although a table it reads changed since: only while other
    readers wait for the fleet at the same time (`_FleetState.readers`; a reader alone waits for a build that began
    after it came), while the answer is current (`_fleet_current`) and was begun after the reader's own newest write
    (`agent_hub.http.writes`): whoever changed something never gets the answer from before its change."""
    if kept is None or state.readers < 2 or not _fleet_current(kept, now, cap):
        return False
    return not _fleet_before_write(reader, kept.began)


def _fleet_before_write(reader: str | None, began: float) -> bool:
    """Whether a build that began at the monotonic time `began` may miss the reader's own newest write
    (`agent_hub.http.writes`, noted after its commit)."""
    wrote = writes.last(reader) if reader is not None else None
    return wrote is not None and wrote >= began


def _fleet_start(context: HubContext, state: _FleetState, loop: asyncio.AbstractEventLoop) -> asyncio.Task[KeptFleet]:
    """Start the next build outside the request (`_fleet_build`, its statements under `task fleet_answer`); it is the
    newest one, also beside an older one that still runs."""
    state.started += 1
    state.running_began = time.monotonic()
    task = loop.create_task(
        _fleet_build(context, state, state.started),
        name="agent-hub-fleet-answer",
        context=timing.owned_context("task", "fleet_answer"),
    )
    state.running = task
    task.add_done_callback(lambda done: _fleet_ended(state, done))
    return task


async def warm_fleet(context: HubContext) -> None:
    """Build the first fleet answer at the hub's start (the lifespan, `agent_hub.app`, before the hub serves), outside
    every request: the readers that come first share a finished answer, and the build's statements and caches are warm
    before the first request. A failure is logged and is no failure of the start: the next reader builds again."""
    loop = asyncio.get_running_loop()
    try:
        await _fleet_start(context, _fleet_state(context, loop), loop)
    except Exception:
        LOG.warning("fleet: the answer could not be built at the start; the first reader builds it", exc_info=True)


def _fleet_kept(context: HubContext, state: _FleetState) -> KeptFleet | None:
    """The newest finished answer of the pool, built on any event loop (the served hub's and a test client's): the
    answer is bytes, so a loop that has built nothing yet shares the others'."""
    loops = _FLEET.get(context.pool, {})
    found = [kept for item in (state, *loops.values()) if (kept := item.kept) is not None]
    return max(found, key=lambda kept: kept.began, default=None)


async def fleet_for(context: HubContext, reader: str | None = None, changes: int | None = None) -> FleetAnswer:
    """The fleet's answer for `reader` (its principal), after its right was checked and the number of changes of the
    tables the answer reads was read in its request (`changes`, `fleet.changes`; None: not read):

    - while none of those tables changed since the last finished answer's build began, that answer without waiting
      (`_fleet_unchanged`), also for a reader alone;
    - else, while other readers wait at the same time, the last finished answer without waiting (`_fleet_shares`), and
      a new build starts in the background if none runs: readers that come together never wait for each other's
      rebuilds;
    - else the build that runs now, while other readers wait with it and it began after the reader's own newest write
      (before the first answer was built, for example);
    - else (a reader alone after a change, or one whose own write is newer than the build that runs) a new build,
      which began after the reader came: every change committed before the reader - its own above all - is in the
      answer it gets.
    """
    loop = asyncio.get_running_loop()
    state = _fleet_state(context, loop)
    state.readers += 1
    try:
        kept = _fleet_kept(context, state)
        running = state.running if state.running is not None and not state.running.done() else None
        now, cap = context.clock(), _fleet_cap(context)
        if _fleet_unchanged(kept, changes, now, cap) and kept is not None:
            return kept.answer
        if _fleet_shares(state, kept, reader, now, cap) and kept is not None:
            if running is None:
                _fleet_start(context, state, loop)
            return kept.answer
        if running is None or state.readers < 2 or _fleet_before_write(reader, state.running_began):
            running = _fleet_start(context, state, loop)
        # shielded: a reader that leaves does not cancel the build the others wait for
        built = await asyncio.shield(running)
        return built.answer
    finally:
        state.readers -= 1


async def _fleet_overview(context: HubContext, now: datetime, online: int, cap: int | None = None) -> FleetAnswer:
    """The answer of `agent_hub.platform.fleet.overview`, encoded (`fleet.encode`, as FastAPI would write it), read in
    two steps on at most two pooled connections at once (rule E-87): the work VMs (the largest read, which selects the
    listed devices itself, `fleet.of_devices`) with their assignments and the pull requests of their CI checks beside
    the listed devices and then their agent VMs, each side in a transaction of its own, so the database reads both at
    the same time while the hub turns the rows into the answer; each side also reads the orgs its rows name
    (`fleet.org_rows`), and the device side the devices' waiting work starts and VM queues; then, in one worker step
    and without a connection, `fleet.assemble` and the encoding - a connection only for the summary of a cut list or
    an org the sides did not ask for. Every statement sees the data committed when it starts (READ COMMITTED), as in
    one transaction, so the answer is the one `overview` gives. `cap`: the hub's cap of the ordinary work VMs now. The
    org's own part of the CI checks (`fleet.CI_PULLS`) leaves the shared answer: each reader gets its own orgs'
    (`get_fleet`)."""

    # each side reads the central executors' hosts itself (`fleet.central_hosts`, one small read), so neither waits for
    # the other; such a host is in no list or total (`fleet`, "Runner devices only")
    def device_side(connection: Any) -> tuple[Any, Any, Any, Any, Any]:
        hidden = fleet.central_hosts(connection)
        listed = fleet.devices_of(connection, now, online, hidden)
        ids = [device["device_id"] for device in listed[0]]
        agent = fleet.agent_vms(connection, ids)
        refs = [*fleet.device_refs(listed[0]), *(vm["org_id"] for vm in agent[0])]
        # the devices' VM start queues, by their keys (FLEET-ASSIGNMENT `vm_queue`)
        queued = (starts.waiting(connection, ids, now), fleet.vm_queues(connection, ids, now))
        return hidden, listed, agent, queued, fleet.org_rows(connection, refs)

    def work_side(connection: Any) -> tuple[Any, Any]:
        work = fleet.work_vms(connection, None, now, fleet.central_hosts(connection))
        return work, fleet.org_rows(connection, (vm["org_id"] for vm in work[0]))

    (hidden, listed, agent, (waits, queues), device_orgs), (work, work_orgs) = await asyncio.gather(
        in_transaction(context, device_side), in_transaction(context, work_side)
    )
    vms = ([*agent[0], *work[0]], agent[1] or work[1])

    def read(work_on: Callable[[Any], Any]) -> Any:
        with transaction(context.pool) as connection:
            return work_on(connection)

    def answer() -> FleetAnswer:
        body = fleet.assemble(
            read,
            now,
            online,
            listed_devices=listed,
            listed_vms=vms,
            waits=waits,
            queues=queues,
            orgs={**work_orgs, **device_orgs},
            hidden=hidden,
            work_cap=cap,
        )
        # the hub's own starts, counted from the memory of the process (agent_hub.health.restarts, no statement)
        body["hub_starts"] = restarts.STATE.served(now)
        pulls = body.pop(fleet.CI_PULLS)
        return fleet.encode(body), pulls

    return await asyncio.to_thread(answer)


async def _fleet_answer(context: HubContext, now: datetime, cap: int | None) -> FleetAnswer:
    """The fleet's answer at `now` (`_fleet_overview`), with the hub's cap of the ordinary work VMs `cap`
    (`_fleet_cap`)."""
    return await _fleet_overview(context, now, context.config.device_online_seconds, cap)


def _with_pulls(shared: bytes, pulls: list[dict[str, Any]]) -> bytes:
    """The shared answer (a JSON object) with the reader's own `ci_pulls` as its last member, written into its last
    brace: the large shared part is never encoded again per reader."""
    own = json.dumps(pulls, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    # one copy of the shared part (a view of it, not a slice)
    return b"".join((memoryview(shared)[:-1], b',"', fleet.CI_PULLS.encode(), b'":', own, b"}"))


@router.get("/v1/platform/fleet", auth="browser", right="platform:admin", read_resource="platform.fleet")
async def get_fleet(context: Context, principal: CurrentPrincipal) -> Response:
    """Every caller's right is checked on its own (`fleet.require_admin`), in the request, before anything of the
    answer is read for it. The answer, the same for every platform admin, is built outside the request and kept
    (`fleet_for`, ADR-1191 section 7): while none of the tables it reads changed (`fleet.changes`, read here after the
    right) every reader gets the last finished answer at once; after a change readers that come together share it
    while the next one is built, a reader alone waits for a build that began after it came, and whoever changed
    something through the hub never gets the answer from before its change. The head,
    repository and pull request of a CI check go only to a reader who is an active member of the check's org
    (`fleet.ci_pulls_for`, read with the right in one transaction): never to another platform admin."""
    user = user_of(principal)

    def admitted(connection: Any) -> tuple[list[str], int]:
        fleet.require_admin(connection, user)
        return fleet.reader_orgs(connection, user), fleet.changes(connection)

    orgs, changes = await in_transaction(context, admitted)
    shared, pulls = await fleet_for(context, str(user), changes)
    return Response(_with_pulls(shared, fleet.ci_pulls_for(pulls, orgs)), media_type="application/json")


@router.put("/v1/platform/devices/{device}/pause", auth="browser", right="platform:operator")
async def put_device_pause(
    device: str, body: PauseRequest, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    now = context.clock()
    user = user_of(principal)
    device_id = path_id(device)
    answer = await in_transaction(
        context, lambda c: pause.set_pause(c, user, device_id, paused=body.paused, reason=body.reason, now=now)
    )
    if answer["changed"] and not body.paused:
        # after commit: the waiting sessions of the device's workgroups may go there now
        signals.emit("device.pause", device_id=device_id)
    return answer


@router.put("/v1/platform/devices/{device}/vm-class", auth="browser", right="platform:operator")
async def put_device_vm_class(
    device: str, body: VmClassRequest, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    now = context.clock()
    user = user_of(principal)
    device_id = path_id(device)
    answer = await in_transaction(
        context, lambda c: vm_class.set_class(c, user, device_id, vm_class=body.vm_class, now=now)
    )
    if answer["changed"]:
        # after commit: the waiting sessions of the device's workgroups are placed by the new class
        signals.emit("device.pause", device_id=device_id)
    return answer


@router.put("/v1/platform/decisions", auth="browser", right="platform:operator")
async def put_platform_decision(
    body: DecisionValueRequest, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    """A platform operator sets a decision of the devices for the platform, a kind or a device (ADR-820)."""
    now = context.clock()
    user = user_of(principal)
    device_id = None if body.device_id is None else UUID(body.device_id)
    answer = await in_transaction(
        context,
        lambda c: decisions.set_value(
            c,
            user,
            field=body.field,
            value=body.value,
            scope=body.scope,
            kind=body.kind,
            device_id=device_id,
            now=now,
        ),
    )
    if answer["changed"] and device_id is not None:
        publish(Audience(kind="device", id=device_id), "reconcile", {})  # the device takes it at once
    return answer


@router.put("/v1/orgs/{org}/devices/{device}/operator-root", auth="browser", right="org:admin")
async def put_device_operator_root(
    org: str, device: str, body: OperatorRootRequest, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    """An organisation's admin sets operator root in the guest VMs of one device of the organisation (ADR-820)."""
    now = context.clock()
    user = user_of(principal)
    org_id, device_id = path_id(org), path_id(device)
    answer = await in_transaction(
        context,
        lambda c: decisions.set_operator_root(c, user, org_id, device_id, body.guest_operator_root, now=now),
    )
    if answer["changed"]:
        publish(Audience(kind="device", id=device_id), "reconcile", {})
    return answer


@router.post(
    "/v1/platform/devices/{device}/retire", auth="browser", right="platform:operator", feature=DEVICE_RETIREMENT
)
async def post_device_retire(
    device: str, body: RetireRequest, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    now = context.clock()
    user = user_of(principal)
    device_id = path_id(device)
    root = context.config.platform_root_key
    online = context.config.device_online_seconds
    done = await in_transaction(
        context,
        lambda c: retire.retire(
            c, user, device_id, reason=body.reason, confirm=body.confirm, root=root, now=now, online_seconds=online
        ),
    )
    if done.answer["changed"]:
        try:  # after commit: a failing fan-out must not turn a stored retirement into an error
            publish(Audience(kind="device", id=device_id), "decertified", {})
            for key_device in done.key_hints:  # the revoked DFX keys and their issuer, as `models.jobs.keys_pass`
                publish(Audience(kind="device", id=key_device), "reconcile", {})
        except Exception:
            LOG.error("device retire: the hints could not be published", exc_info=True)
        signals.emit("device.retired", device_id=device_id)
    return done.answer


@router.post("/v1/invites/lookup", auth="anon", right="anon")
async def lookup_invite(body: LookupRequest, context: Context) -> dict[str, Any]:
    now = context.clock()
    return await in_transaction(context, lambda c: invite_lookup.lookup(c, body.invite_id, now, body.lookup_sig))
