"""Controlled subagents of one daemon (05-runner.md section 13, 03-api.md sections 8.1, 8.3 and 9, ADR-038, ADR-088).

`Subagents` (one per daemon, `controller_for(context)`) is the platform side of a child session's life:

- **Start** (`start_child`, the executor of `subagent.request`, `executors.py`): only after the hub accepted the
  operation and named the child (`child_session_id`). The child is started through the session start of RUN-04
  (`SessionService.schedule_start`) with `depth = parent.depth + 1`, the parent as `parent_session_id`, the parent's
  task, owner and model (or the requested, checked `model_id`, or the task's model); the parent's VM is its first
  preference, and it is placed by the rules of a new task (`vm.lifecycle`, ADR-075 addendum 9): a full, unmeasured,
  outdated or older-size parent VM gives it another VM of the workgroup, and a stalled start is set up again on another
  VM (`startguard`, the request is kept until the agent started, `forget_started`; ADR-364 addendum 1). The hub lists
  the child only later, but it decided the child's model access with the registration of the operation and named it
  in the answer (`child_access`, ADR-818 section 5): the child starts on exactly that access (`child_desired`,
  `model.ordered`), and this device probes and chooses none - without an order the start fails
  `access_order_missing`. The child runs the model the hub decided its access for (`child_model` of the registration
  answer), required where the hub says so, also when its request named another one: the hub may put a model in place
  of the requested one (the base's model of Review 2, ADR-1882 amendment of 2026-12-23), and its order serves that
  model. The start keeps it with the child's first instruction (`instructions.requested_model`), so its resume and a
  start set up again run it too (`prompts.resume.child_model`). An answer whose `child_model` names no model counts as
  well: the child starts on its program's default, in place of a requested model its provider retired (ADR-1027
  amendment of 2026-12-29). Only without an answer about the model (an older hub, a forgotten answer of a child the
  device state does not list) does a requested `model_id` count, as a required model; an ordered access whose catalog
  does not serve the child's model is refused by the runner's own check, never replaced by another model. A child that
  names no model runs the model the hub decided its access for (`child_model` of the registration answer: the task's
  model as a required model, the model of the binding it takes over from its parent, ADR-791, or the owner's
  default). When nothing of the answer is remembered any more, a child runs the model its entry of the device state
  names (`listed_model`), and only without either one that named none runs the model its parent runs on; a child whose
  order names no access fails with the hub's reason (`model_access_unavailable`, `model_quota_exhausted`). When the
  hub named the model of such a child as the one of the task owner's setting for subagents (`child_model.source`,
  ADR-1032 section 3), its `subagent.request` fails with a sentence that names the model, the setting and the two
  ways on (`orders.setting_failure`), instead of answering the ID of a session that failed. The
  request amender
  (`amend`, `session_request.py`) gives it the initial prompt `"Purpose: <purpose>\\n\\n<prompt>"` (prompt ID =
  operation ID) with the child's sender line (ADR-083 section 1, `prompts.speaker.for_child`: written by the parent
  session, which works on an instruction of the acting user of the `subagent.request`, `operation.actor_id`), the
  resource limits (`rules.child_limits`: `RuntimeMaxSec` = the runtime setting when set) and the harness line of 05
  section 13; a session with `depth` > 0 that this controller did not ask for is never started (the amender refuses it,
  the start fails). The operation's result is `{session_id}` once the start ran; a child whose start failed is `failed`
  like any session. The request is the child's first instruction (`turns.Turns.record_request`).
- **Full child** (ADR-088 section 1, `turns.py`): a child whose VM runs a guest that knows ADR-088
  (`guest_features.current_guest`) keeps running after a turn: the parent is pinged per turn, follow-up instructions
  (`subagent.instruct`) are handed over one per turn, an idle child is suspended after the device's idle time
  (`idle_seconds`) and resumed by its next instruction or a person's terminal (`turns.Turns.wake_child`), and it ends
  with `subagent.stop`, its parent's end, the task's close or the runtime setting. While a person's terminal is
  attached to its pane (KONZEPT E-56, `terminal.attached`) it is not suspended, and its idle time counts from when the
  last terminal left (`on_pane_at`), as for a main session. The rest of this docstring describes what both kinds share
  and the older guest.
- **One shot** (`tick`, task `subagents`, woken by the state observer of `session_state.py`): a child on an older
  guest that became `idle` - its first turn ended - is ended after `GRACE_S` (the guest writes the last assistant
  message of the transcript after one quiet second): `stopping`, the guest's `stop`, `stopped`
  (`sessions.stop.stop_session`). When that turn ended with `StopFailure` (the guest's hook record), the child is
  `failed` with `agent_exited` instead.
- **Runtime** (`tick`): when the hub sets a runtime (`limits`, setting `subagent_max_runtime_seconds` > 0, ADR-088
  section 2), a child running that long since its creation is `failed` with `runtime_exceeded` and its
  guest session is stopped; the unit's own `RuntimeMaxSec` (started later) is the second line.
- **Result** (`view`, `get_subagent_result`, `query_tools.py`): only for a child of the calling session (same task):
  its state; once `stopped` and settled the final text (`results.final_text`) and the end time; `failed` with the end
  time. Settled = `SETTLE_S` after the end was first seen (transcript records that follow the end) and the VM's journal
  handled up to the guest's journal head of that moment, at the latest after `SETTLE_MAX_S`. Waits up to
  `wait_seconds` for an answer with `finished_at`. A full child answers about its newest instruction
  (`turns.Turns.view`); this is the answer of a child on an older guest.
- **Ping** (`tick`): when a child's end has settled, once per daemon, the `subagent.finished` notifier
  (`extensions.finished_notifier`, RUN-14) is called for a parent that has not ended, with a stable ping ID (a restart
  pings recently ended children again; the guest recognises the ID; of a full child the ID of its newest
  instruction, `turns.ping_id`); without one the end is logged.
- **Reads** (`spawn_query`, the `platform.query` journal handler): every forwarded read of a tool with a provider is
  answered by the registered `QueryTool` with the person of the turn the journal handler captured when the read arrived
  (ADR-089 section 1; for the audit only, ADR-636), recorded as `read.session.<tool>` audit (naming the workgroup read
  and that person,
  `read_wg_id`/`triggered_by`) and - when the tool checked the arguments - as `platform.read` event, then answered to
  the guest - once per pending call, at most `MAX_READS_PER_SESSION` at a time per session: a further read waits up to
  `PLACE_WAIT_S` for a place (a read with `wait_seconds` then waits that much less) and only then is refused
  (`query_refused`, HOT-51 stage 2); a waiting read of `WAITING_TOOLS` takes no place but counts against
  `MAX_WAITING_READS_PER_SESSION` (HOT-52). The event body must match `events/platform.read.json`, whose `arguments`
  are the tool's input schema, so arguments no tool vouched for are never sealed (decisions KOR-03, AUD-01 A-18): a
  call the tool refused as `params_invalid` or that failed inside the tool gets only the audit (`failed`) and a fact
  line (`query_arguments_refused` / `query_failed`). A read of a tool without provider is left to the guest's timeout.
  The read waits for its audit and event at most `RECORD_WAIT_S` (they take the device's outbox lock); then
  it is answered first and they are written when the lock comes (`query_audit_late`, HOT-46). With the journal
  record's time (`requested_at`) the answer is measured for the alarm of slow reads (`sessions.readwatch`).
- **Reconcile** (`reconcile`, step 55): what RUN-04's step leaves to this area for `depth` > 0 - stop a child the hub
  no longer lists (unless it was created within `FRESH_S`: the desired state may predate its start) or marks
  `stopping`, or whose workgroup is no longer assigned (`unassigned`); a child it marks `stopping` with
  `end_keeps_jobs` - it ends it because its job is done, ADR-088 amendment PR-5819 - is stopped only once no job runs
  that its end would end (`turns.Turns.end_ordered`; one whose stop began already goes on as every stop), as soon as
  the last such job ended (`_follow`); stop in its
  guest a child that ended while its VM did not run, once that VM runs again (`stop_left`); fail a child left in a
  start state without a
  start task (`device_shutdown`) and stop its guest session, unless its request still executes and takes the start up
  again (`_take_up`, PR 3021); fail a child the hub lists as `requested` that this
  device never started and no pending request of its task can still start (`agent_start_failed`); end a child the hub
  still lists in any other state that the store does not know and no start or pending request of its task can still
  record (a wiped store: `SessionService.store_lost`, `device_shutdown` or `stopped`; the parent's ping follows from
  `tick`, KOR-09). The reconcile never starts a child of this device's sessions.
- **A child refused for capacity** (`retries.py`, the owner's order of 2026-12-15): a child a device refused for lack
  of capacity before it started waits for the hub's decision in `refused_children` (no clock of this device);
  `view`, `subagent.instruct` and `subagent.stop` with its ID act on the newest attempt, its own end is pinged only when
  the hub lists no attempt, and the answer of a failed or waiting child names the reason (`reason`, `cause`) for a
  guest that knows them.
- **Children on another device** (ADR-631 section 7, `remote.py`): a child the hub placed on another device is no
  session row here (`runner.remote_child`), so none of the above touches it; `start_child`, `turns.Turns.instruct`,
  `turns.Turns.stop`, `view` and `tick` hand it to `remote.Remote`, and the reconcile updates its state from
  `remote_children`. A child the hub placed here for a parent on another device (`parent_elsewhere`) is started by the
  reconcile with its listed request and gets its listed instructions (`remote.Remote.place`); from then on it is a
  local child like any other. So is a child the hub placed beside its parent here after its registration (ADR-2928):
  the reconcile starts it from the parent's own operation, never only a child this controller asked for itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import math
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from agent_runner.errors import RunnerError
from agent_runner.guestlink import cursor
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.model import ordered, orders
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.orgs.db import session as store_session
from agent_runner.pings import note
from agent_runner.pings.send import stable_ping_id
from agent_runner.profiles import check as profile_check
from agent_runner.prompts import speaker
from agent_runner.prompts.resume import child_model, desired_of, listed
from agent_runner.selfcheck.check import ending
from agent_runner.sessions import records
from agent_runner.sessions.desired import Desired, Program, desired_sessions, with_program, workgroup_cpus
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.events import fail, session_event
from agent_runner.sessions.extensions import InitialPrompt
from agent_runner.sessions.readwatch import watch_for
from agent_runner.sessions.records import FINAL, START_CHAIN, LocalSession, time_text
from agent_runner.sessions.stop import stop_guest, stop_session
from agent_runner.store.pool import reader
from agent_runner.subagents import limits as subagent_limits
from agent_runner.subagents import remote, results, retries, store
from agent_runner.subagents.extensions import (
    FinishedPing,
    Notify,
    QueryCall,
    QueryOutcome,
    QueryTool,
    failure,
    finished_notifier,
    query_tools,
)
from agent_runner.subagents.guest_features import HARNESS_CORE, current_guest
from agent_runner.subagents.instructions import Instruction
from agent_runner.subagents.rules import child_limits, harness_line, initial_prompt
from agent_runner.subagents.turns import WAIT_S, Turns, passed_on
from agent_runner.terminal import attached
from agent_runner.vm import records as vm_records
from agent_runner.vm.records import VmRow

ATTRIBUTE = "subagent_controller"
STARTING = "agent_starting"
"""The start state in which a child's request is kept (`forget_started`)."""
TICK_S = 1.0
FOLLOW_S = 0.5
"""The pause before a kept end is followed again after a look that still found a job (`Subagents._follow`)."""
GRACE_S = 2.0
SETTLE_S = 2.0
SETTLE_MAX_S = 30.0
FRESH_S = 60.0
MAX_READS_PER_SESSION = 4
PLACE_WAIT_S = 5.0
"""The longest a read waits for one of its session's `MAX_READS_PER_SESSION` places; well inside the guest's read
limit of 10 s (`agent_guest.mcp_tools._forward.READ_WAIT_SECONDS`). A read with `wait_seconds` waits that much less
after a wait for its place, so it still answers within the guest's limit."""
BUSY = (
    f"Too many reads of this session run at once; this one waited {PLACE_WAIT_S:g} s for a free place. Wait until one "
    "of your running reads has ended, then try again."
)
BUSY_WAITING = (
    "Too many waiting reads (get_operation or get_subagent_result with wait_seconds) of this session run at once. "
    "Wait until one of them has ended, then try again."
)
MAX_WAITING_READS_PER_SESSION = 16
"""Waiting reads (`waits`) of one session at a time: a limit of their own, so a session following its pending
operations is never refused by its own waits and still cannot hold the read lane with any number of them."""
WAITING_TOOLS = frozenset({"get_operation", "get_subagent_result"})
"""Reads that mostly wait (`wait_seconds`, up to 30 s each): they count against `MAX_WAITING_READS_PER_SESSION`,
not against `MAX_READS_PER_SESSION`
(HOT-52: an agent that followed its pending operations with `get_operation` was refused "Too many reads of this
session run at once" while its own waits held every slot; a waiting read polls the read lane once a second)."""


def waits(tool: str, arguments: Mapping[str, Any]) -> bool:
    """A read of `WAITING_TOOLS` with a positive `wait_seconds`."""
    seconds = arguments.get("wait_seconds", 0)
    return tool in WAITING_TOOLS and type(seconds) is int and seconds > 0


PENDING_MEMORY = 4096
WAIT_POLL_S = 0.5
MAX_WAIT_S = 30
ANSWER_ATTEMPTS = 3
ANSWER_BACKOFF_S = 1.0
RECORD_WAIT_S = 0.25
"""The longest a read waits for its audit before it is answered (`_recorded`, HOT-46)."""
QUERY_KIND = "platform.query"
"""The journal kind of a forwarded read (`subagents.journal.KIND`)."""
IDLE_S = 1800.0
"""The idle time of a controller built without one (tests); the daemon passes the hub's `idle.session_s` (ADR-820,
`Config.session_idle_seconds`). The constant itself moves with WP-07 (SE-27)."""
INTERRUPTED = frozenset({"requested", "vm_assigning", "vm_ready", "sandbox_ready"})
ORPHAN_REASON = "agent_start_failed"
NO_LOCAL = frozenset({"requested", "stopped", "failed"})
"""Desired states for which a missing local child is expected (`sessions.service.NO_LOCAL`, compared by a test)."""
NOT_CHILD = "Only child sessions of this session can be read."
CUT_OFF = "A restart of the runner cut off the start of the subagent; the platform starts it again by itself."
"""The sentence of an attempt that could not take the start up again yet (`Subagents._take_up`)."""
NOT_TAKEN_UP = (
    "A restart of the runner cut off the start of the subagent, and the platform could not take it up again: request"
    " the subagent again."
)
"""The same after the operation's last attempt: nothing starts it again by itself any more."""
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _shortened(arguments: Mapping[str, Any], waited: float) -> Mapping[str, Any]:
    """The arguments a read is answered with after it waited `waited` seconds for its place: its `wait_seconds`
    (an int, `get_operation`/`get_subagent_result`) less the started seconds waited, at least 0. A value outside
    0..`MAX_WAIT_S` stays as asked, so the tool refuses it as before and no shortened value passes its check while the
    original is sealed."""
    wait = arguments.get("wait_seconds")
    if type(wait) is not int or not 0 <= wait <= MAX_WAIT_S or waited <= 0:
        return arguments
    return {**arguments, "wait_seconds": max(0, wait - math.ceil(waited))}


def ping_id(child_session_id: str) -> str:
    """A stable ping ID per child, so a repeated ping is recognised by the guest (`ping_id` is idempotent);
    UUIDv7-shaped as the guest contract requires (`pings.send.stable_ping_id`, RUN-14)."""
    return stable_ping_id("subagent.finished", child_session_id)


def child_desired(
    parent: LocalSession,
    child_id: str,
    model_id: object = None,
    order: orders.Order | None = None,
    decided: orders.ChildModel | None = None,
    *,
    vm_cpus: int | None = None,
) -> Desired:
    """The child's start as the session start needs it. The hub lists the child only with a later desired state;
    its model access is the access order the registration answer named for it (`order`: `child_access`, ADR-818
    section 5) and nothing else - no entry of the parent stands in for a decision (ADR-818 section 10), and a child
    without an order gets no access (`access_order_missing`). The model is the one the hub decided the child's
    access for (`decided`: `child_model` of the registration answer, `orders.model_pref`), required where the hub
    says so - also when the request named another one: the hub may put a model in place of the requested one (the
    base's model of Review 2 for a preferred one it cannot use, ADR-1882 amendment of 2026-12-23), and its order
    serves the model it decided, not the request's. An answer that names no model (`model_id` null) is the hub's
    decision too: the program's default, for example in place of a requested model its provider retired (rule E-76,
    ADR-1027 amendment of 2026-12-29). Otherwise, for a request that names a model, the hub decides for that model, so
    the two are the same. Only without `child_model` (`decided` None: an older hub that does not decide the model)
    does the requested one count - then required, and the runner's check refuses an ordered access that does not serve
    it (`Desired.model_required`). The decided model of a child whose request named none: the model of the task
    owner's setting for subagents as a required model (ADR-1032 section 2: before the task's), else the task's model
    as a required model (ADR-641 section 2: every session of the task runs it, also a subagent that names none, while
    that setting is null), or the owner's default as a preference. Only without an answer and without a model of the
    request it is the model its parent runs on, a preference (`start_child` reads the child's entry first). The access
    preference only fills the entry: the parent's recorded access. `vm_cpus` is the size of a new VM of the
    child: the hub's `child_vm_cpus` of the registration answer, else its `vm_cpus` of the entries of its workgroup
    (`Subagents._child_cpus`)."""
    assert parent.owner_id is not None
    assert parent.model_access is not None
    model, required = orders.model_pref(decided, parent.model_id)
    if decided is None and isinstance(model_id, str) and model_id:
        # only without the hub's answer about the model: the request's own, required (an older hub)
        model, required = model_id, True
    return Desired(
        session_id=child_id,
        task_id=parent.task_id,
        org_id=parent.org_id,
        wg_id=parent.wg_id,
        state="requested",
        parent_session_id=parent.id,
        depth=parent.depth + 1,
        owner_id=parent.owner_id,
        model_access_pref=parent.model_access,
        model_id_pref=model,
        vm_cpus=vm_cpus,
        model_required=required,
        access=order,
    )


def listed_model(env: Any, desired: Desired) -> Desired:
    """The child's start with the model its entry of the device state names, for a start that remembers no model of
    the registration answer: the device state lists the child already - its entry counts from then on, and what the
    answer named is dropped (`orders.forget`) -, or the daemon restarted since the registration and its memory is
    empty. `model_id_pref` and `model_required` of the entry, as `prompts.resume.desired_of` reads them (the task's
    model as a required model, ADR-641 section 2; the model of the child's binding, ADR-791), and the binding itself.
    A child the device state does not list, and an entry that is malformed or names another task, leave the start as
    it is."""
    entry = listed(env, desired.session_id)
    if entry is None:
        return desired
    with contextlib.suppress(ValueError):
        for found in desired_sessions({"sessions": [entry]}):
            if (found.task_id, found.org_id, found.wg_id) == (desired.task_id, desired.org_id, desired.wg_id):
                return replace(
                    desired,
                    model_id_pref=found.model_id_pref,
                    model_required=found.model_required,
                    bound_family=found.bound_family,
                    bound_model_id=found.bound_model_id,
                )
    return desired


def child_program(env: Any, child: str) -> tuple[str, Program] | None:
    """The agent program of a child this device starts, with the hub's decision for it (ADR-1027): what its registration
    answer named (`child_program`, `orders.remembered_program`), else - once the device state lists the child, which
    drops the remembered one - its entry (`agent_program`, `program`); None for the first program and for an entry that
    is malformed."""
    named = orders.remembered_program(env.context, child)
    entry = listed(env, child) if named is None else None
    if entry is None:
        return named
    with contextlib.suppress(ValueError):
        for found in desired_sessions({"sessions": [entry]}):
            if found.agent_program is not None and found.program is not None:
                return found.agent_program, found.program
    return None


@dataclass(frozen=True)
class ChildSpec:
    """What the platform asked for: the operation, the parent, purpose and prompt. Not the parent's VM: the child is
    placed by the rules of every session and may get another VM of the workgroup (ADR-075 addendum 9). Kept from the
    request until the child's agent started (`forget_started`): a stalled start is set up again on another VM with
    the same request (`startguard`, ADR-364 addendum 1)."""

    operation_id: str
    parent_id: str
    task_id: str
    purpose: str
    prompt: str
    actor_id: str | None = None
    """The acting user of the `subagent.request` (ADR-070): the person the child's sender line names."""


def _spec(ctx: OperationContext) -> ChildSpec:
    """What the `subagent.request` of `ctx` asked for."""
    return ChildSpec(
        operation_id=ctx.operation.id,
        parent_id=ctx.session.id,
        task_id=ctx.session.task_id,
        purpose=str(ctx.params["purpose"]),
        prompt=str(ctx.params["prompt"]),
        actor_id=passed_on(ctx.operation),  # never the guessed writer of a typed turn (ADR-636 point 5)
    )


class Subagents:
    def __init__(
        self,
        env: SessionEnv,
        service: Any,
        *,
        notify: Notify | None = None,
        tools: Mapping[str, QueryTool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wall: Callable[[], float] | None = None,
        idle_seconds: float | Callable[[], float] = IDLE_S,
    ) -> None:
        self.env = env
        self.service = service
        self._idle_seconds: float | Callable[[], float] = idle_seconds
        self.notify = notify
        self.tools = dict(tools or {})
        self.sleep = sleep
        self.wall = wall or env.wall
        self.specs: dict[str, ChildSpec] = {}
        self.idle_since: dict[str, float] = {}
        self.on_pane_at: dict[str, float] = {}
        """When a person's terminal was last seen on a child's pane (`terminal.attached`, KONZEPT E-56): the idle
        suspension counts the child's rest from then (`_full`)."""
        self.ending: dict[str, asyncio.Task[None]] = {}
        self.following: dict[str, asyncio.Task[None]] = {}
        """Per child whose ordered end a job keeps the task that waits for the end of that job (`_follow`)."""
        self.final_seen: dict[str, float] = {}
        self.texts: dict[str, str] = {}
        self.notified: set[str] = set()
        self.heads: dict[str, int] = {}
        self.answered: dict[str, None] = {}
        self.reading: Counter[str] = Counter()
        """The reads of each session under way that take a place (not `waits`), those waiting for one included."""
        self.places: dict[str, asyncio.Semaphore] = {}
        """The `MAX_READS_PER_SESSION` places of each session with a read under way (`_query`)."""
        self.waiting: Counter[str] = Counter()
        """Waiting reads per session (`MAX_WAITING_READS_PER_SESSION`)."""
        self.queries: set[asyncio.Task[None]] = set()
        self.records: set[asyncio.Task[None]] = set()
        """Audits of answered reads still waiting for the outbox lock (`_recorded`)."""
        self.trigger = asyncio.Event()
        self.turns = Turns(self)
        self.remote = remote.Remote(self)
        """The children on another device than their parent (ADR-631 section 7, `remote.py`)."""

    @property
    def idle_seconds(self) -> float:
        """An idle full child is suspended after this time, as a main session. The daemon reads the hub's
        `idle.session_s` at each use: the hub names a shorter time while other sessions wait for room (ADR-820)."""
        return self._idle_seconds() if callable(self._idle_seconds) else self._idle_seconds

    @idle_seconds.setter
    def idle_seconds(self, value: float) -> None:
        self._idle_seconds = value

    def line(self, text: str) -> None:
        self.env.log(f"runner.subagents {text}")

    def wake(self) -> None:
        self.trigger.set()
        self.turns.wake()

    # -- start ---------------------------------------------------------------------------------------------------

    def _child_cpus(self, child: str, wg_id: str) -> int | None:
        """The size of a new VM of the child (ADR-1085): the hub's `child_vm_cpus` of the registration answer, else the
        `vm_cpus` the device state names for the sessions of its workgroup; None when the hub named neither - the VM
        manager then starts no new VM for it (`vm_start_failed` `vm_size_invalid`), never one of a guessed size."""
        named = orders.remembered_cpus(self.env.context, child)
        return named if named is not None else workgroup_cpus(self.env.desired, wg_id)

    async def start_child(self, ctx: OperationContext) -> dict[str, Any]:
        op, parent = ctx.operation, ctx.session
        child = op.child_session_id
        if child is None or child == parent.id or parent.owner_id is None or parent.model_access is None:
            raise OperationFailed("upstream_error", message="The hub named no valid child session.")
        if parent.state in FINAL or parent.state == "stopping":
            raise OperationFailed("not_found", message="The requesting session has ended.")
        too_deep = subagent_limits.depth_refusal(subagent_limits.of(self.env.desired), parent.depth)
        if too_deep is not None:
            raise OperationFailed("limit_exceeded", message=too_deep)
        async with store_session(self.env.db) as conn:
            known = await records.get(conn, child)
            placed = await remote.get(conn, child)
            retried = await retries.current(conn, child) != child
        if known is None and retried:
            # the hub withdrew the start while the daemon was down (ADR-2928): its attempt answers under this ID
            return {"session_id": child}
        if placed is not None:
            return await self.remote.start(ctx, placed)  # ADR-631 section 7: the hub placed it on another device
        if known is not None:
            return await self._known(ctx, known)
        # the child's order says what it gets (`child_access` of the registration answer): no probe of this device
        order = orders.remembered(self.env.context, child)
        decided = orders.remembered_model(self.env.context, child)
        requested = ctx.params.get("model_id")
        named = isinstance(requested, str) and bool(requested)
        desired = child_desired(parent, child, requested, order, decided, vm_cpus=self._child_cpus(child, parent.wg_id))
        if decided is None and (orders.obeys(self.env.desired) or not named):
            # nothing of the registration answer names a model any more: the model of the child's entry when the
            # device state lists it, never silently the parent's (`listed_model`) - nor, towards a hub that decides
            # the model access, the request's (rule E-76)
            desired = listed_model(self.env, desired)
        # the agent program the hub named for the child, with its model (ADR-1027); none: the first program
        desired = with_program(desired, child_program(self.env, child))
        if ctx.resumed and order is None and decided is None:
            # the daemon restarted before the start: what the registration answer named is gone with its memory, and
            # the child's entry of the device state names it (`_named_again`)
            desired = await self._named_again(ctx, child, desired)
        if await self._in_task_vm(parent):
            # a test workgroup (ADR-112): the child lives in its parent's VM, which was made for their task alone
            desired = replace(desired, vm_dedicated=True)
        self.specs[child] = _spec(ctx)
        # the model the child's request runs on - the hub's decision, else the request's -, kept for its resume and a
        # start set up again (`prompts.resume.child_model`): the empty text for the program's default, so the request's
        # model never comes back (`instructions.requested_model`); none for a request that named none
        model = (desired.model_id_pref or "") if named else None
        await self.turns.record_request(op, child, parent.id, model=model)
        try:
            if not self.service.schedule_start(desired):
                raise OperationFailed("upstream_error", message="The child session is already being handled.")
            with contextlib.suppress(Exception):
                await asyncio.shield(self.service.tasks[child])
        finally:
            await self.forget_started(child)
        self.line(f"started child_session_id={child} parent_session_id={parent.id} operation_id={op.id}")
        self.wake()
        async with store_session(self.env.db) as conn:
            started = await records.get(conn, child)
        unserved = orders.setting_failure(decided, order, None if started is None else started.state)
        if unserved is not None:
            # the hub named the model as the one of the owner's setting for subagents and ordered no access for it:
            # the parent learns where the model came from and what to do (ADR-1032 section 3)
            self.line(f"setting_model_unserved child_session_id={child} operation_id={op.id}")
            raise OperationFailed("upstream_error", message=unserved)
        return {"session_id": child}

    async def _known(self, ctx: OperationContext, known: LocalSession) -> dict[str, Any]:
        """The answer for a child this device has already: its own ID, after its start went on when a restart cut it
        off (`_take_up`)."""
        if known.parent_id != ctx.session.id or known.task_id != ctx.session.task_id:
            raise OperationFailed("upstream_error", message="The hub named another session as the child.")
        if ctx.resumed and known.state in INTERRUPTED and known.id not in self.service.tasks:
            await self._take_up(ctx, known)
        return {"session_id": known.id}

    @staticmethod
    def _cut_off(ctx: OperationContext) -> OperationFailed:
        """The failure of an attempt that could not take the start up: tried again, with the true sentence at last."""
        return OperationFailed("upstream_error", retryable=True, message=NOT_TAKEN_UP if ctx.last else CUT_OFF)

    async def _named_again(self, ctx: OperationContext, child: str, desired: Desired) -> Desired:
        """The child's start as the device state names it, for a start whose registration answer went with the memory
        of the daemon before this one: with the access order of its entry. The first device state after the restart is
        waited for, however long the hub is away: before it nothing says whether the child is listed, and the few
        attempts of the operation would be used up. A device state without the child is retryable, never a start
        without the hub's decision."""
        while self.env.desired is None:
            await self.sleep(WAIT_S)
        entry = listed(self.env, child)
        if entry is not None:
            with contextlib.suppress(ValueError):
                for found in desired_sessions({"sessions": [entry]}):
                    if (found.task_id, found.org_id, found.wg_id) == (desired.task_id, desired.org_id, desired.wg_id):
                        return found
        raise self._cut_off(ctx)

    async def _take_up(self, ctx: OperationContext, known: LocalSession) -> None:
        """Go on with the child's start a restart of the daemon cut off (`Starter.take_up`, PR 3021): with the same
        request, and the access and model of its entry of the device state or, while remembered, of its registration."""
        child = known.id
        desired = desired_of(self.env, known)
        if orders.remembered(self.env.context, child) is None:
            desired = await self._named_again(ctx, child, desired)
        desired = await child_model(self.env, desired)
        if await self._in_task_vm(ctx.session):
            desired = replace(desired, vm_dedicated=True)
        self.specs[child] = _spec(ctx)
        try:
            if not self.service.schedule(child, self.service.starter.take_up(known, desired)):
                raise self._cut_off(ctx)
            with contextlib.suppress(Exception):
                await asyncio.shield(self.service.tasks[child])
        finally:
            await self.forget_started(child)
        self.line(f"taken_up child_session_id={child} operation_id={ctx.operation.id}")
        self.wake()

    async def forget_started(self, child: str) -> None:
        """Drop the request of `child` once its start ended, unless its agent is still starting (`agent_starting`): the
        start guard may set that start up again on another VM, and the request is completed again from it (`amend`).
        A child that moves on is dropped by `observed`, one that ends by `reconcile`."""
        async with store_session(self.env.db) as conn:
            found = await records.get(conn, child)
        if found is None or found.state != STARTING:
            self.specs.pop(child, None)

    async def _in_task_vm(self, parent: LocalSession) -> bool:
        """The parent runs in a VM made for its task (`runner.vm.dedicated_task_id`, ADR-112)."""
        row = None if parent.vm_id is None else await vm_records.get(self.env.db, parent.vm_id)
        return row is not None and row.dedicated_task_id == parent.task_id

    async def amend(self, session: LocalSession, request: dict[str, Any]) -> None:
        """The `POST /v1/sessions` request of a child: initial prompt, limits, harness line (05 section 13)."""
        spec = self.specs.get(session.id)
        # a new child may start on another VM of the workgroup when its parent's VM has no room (ADR-364 addendum 1)
        if spec is None or spec.parent_id != session.parent_id or spec.task_id != session.task_id:
            raise RunnerError("subagent_not_requested")
        text = initial_prompt(spec.purpose, spec.prompt)
        async with store_session(self.env.db) as conn:
            line = await speaker.for_child(
                conn,
                self.env.storage_key,
                org_id=session.org_id,
                parent_id=spec.parent_id,
                actor_id=spec.actor_id,
                text=text,
            )
        request["initial_prompt"] = InitialPrompt(prompt_id=spec.operation_id, text=text, speaker=line).body()
        request["limits"] = child_limits(subagent_limits.of(self.env.desired)).body()
        line = harness_line(spec.parent_id, spec.task_id, current=await self.turns.current(session))
        await self._add_line(session, request, line)

    async def resume_request(self, session: LocalSession, request: dict[str, Any]) -> None:
        """The `POST /v1/sessions` request of a resumed full child (`turns.py`): its limits and harness line."""
        request["limits"] = child_limits(subagent_limits.of(self.env.desired)).body()
        assert session.parent_id is not None
        await self._add_line(session, request, harness_line(session.parent_id, session.task_id, current=True))

    async def _add_line(self, session: LocalSession, request: dict[str, Any], line: str) -> None:
        """Add the harness line of a child, except for a guest with the change HARNESS-CORE, whose rules and session
        block say the same."""
        if await current_guest(self.env.db, session.vm_id, HARNESS_CORE):
            return
        harness = request["harness"]
        harness["context_markdown"] = str(harness["context_markdown"]).rstrip("\n") + "\n" + line

    # -- life of the children ------------------------------------------------------------------------------------

    def observed(self, session: LocalSession) -> None:
        """A `session.state` record of a child was handled (journal transaction): note an idle start, drop the request
        of a child whose agent started (`forget_started`), wake the loop."""
        if session.state != STARTING and session.id not in self.service.tasks:
            self.specs.pop(session.id, None)
        if session.state == "idle":
            self.idle_since.setdefault(session.id, self.env.clock())
        self.wake()

    async def settled(self, child: LocalSession) -> bool:
        """An ended child whose last records arrived (a failed child has no final text): `SETTLE_S` after its end was
        first seen, and the VM's journal handled up to the guest's journal head of that moment (a lagging reader); at
        the latest `SETTLE_MAX_S` after the end."""
        if child.state == "failed":
            return True
        return await self.settled_since(child.id, child.vm_id, self.final_seen, self.heads)

    async def settled_since(
        self, key: str, vm_id: str | None, seen_at: dict[str, float], heads: dict[str, int]
    ) -> bool:
        """The end named `key` (a child's, or a turn's, `turns.py`) settled: `seen_at` and `heads` keep when it was
        first seen and the guest's journal head of that moment."""
        now = self.env.clock()
        seen = seen_at.setdefault(key, now)
        if now - seen < SETTLE_S:
            return False
        if now - seen >= SETTLE_MAX_S or vm_id is None:
            return True
        head = heads.get(key)
        if head is None:
            head = heads[key] = await self._journal_head(vm_id)
        return await cursor.load_cursor(reader(self.env.db), vm_id) >= head

    async def _journal_head(self, vm_id: str) -> int:
        """The guest journal's head of the VM, 0 when the VM does not run or cannot be reached (nothing to wait for)."""
        row = await vm_records.get(reader(self.env.db), vm_id)
        if row is None or row.state != "running":
            return 0
        try:
            async with await self.env.client(row) as guest:
                page = await guest.journal(await cursor.load_cursor(reader(self.env.db), vm_id), limit=1, wait=0)
        except (GuestError, RunnerError):
            return 0
        return page.head

    def _spawn_end(self, child_id: str, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.ensure_future(work)
        self.ending[child_id] = task
        task.add_done_callback(functools.partial(self._ended_task, child_id))

    def _ended_task(self, child_id: str, task: asyncio.Task[None]) -> None:
        self.ending.pop(child_id, None)
        if task.cancelled():
            return
        if task.exception() is not None:
            self.line(f"end_failed child_session_id={child_id} error={type(task.exception()).__name__}")
        if child_id in self.turns.end_waits and child_id not in self.following:
            self.following[child_id] = follower = asyncio.ensure_future(self._follow(child_id))
            follower.add_done_callback(functools.partial(self._followed, child_id))

    async def _follow(self, child_id: str) -> None:
        """Carry out the end of a child that a job keeps (`turns.Turns.end_ordered`) as soon as that job ended, not with
        the next periodic reconcile: wait for the end of a job or test run that may keep it, then look again, until the
        child ended or only the hub's word keeps it (`turns.Turns.job_ended`). It takes no place in `ending`, so every
        other stop of the child goes on meanwhile."""
        while child_id in self.turns.end_waits and await self.turns.job_ended(child_id):
            if child_id not in self.service.tasks and child_id not in self.ending:
                self._spawn_end(child_id, self.turns.end_ordered(child_id))
            if child_id in self.ending:
                await asyncio.wait({self.ending[child_id]})
            if child_id in self.turns.end_waits:
                await self.sleep(FOLLOW_S)

    def _followed(self, child_id: str, task: asyncio.Task[None]) -> None:
        self.following.pop(child_id, None)
        if not task.cancelled() and task.exception() is not None:  # the next reconcile looks again
            self.line(f"follow_failed child_session_id={child_id} error={type(task.exception()).__name__}")

    async def tick(self) -> None:
        """One pass over the children (see the module docstring)."""
        async with store_session(self.env.db) as conn:
            found = await store.children(conn)
        now = self.env.clock()
        self._prune({child.id for child in found})
        settings = subagent_limits.of(self.env.desired)
        runtime = 0 if settings is None else settings.max_runtime_seconds
        survey = self.turns.surveyor([child for child in found if child.state not in FINAL])
        # a person's terminal is or was on a child's pane (KONZEPT E-56): its rest restarts from now (`_full`)
        for child_id in attached.touched(attached.SUBAGENTS):
            self.on_pane_at[child_id] = now
        for child in found:
            if child.state != "idle":
                self.idle_since.pop(child.id, None)
            if child.state in FINAL:
                await self._ended(child)
            elif child.id in self.ending or child.state == "stopping":
                continue
            elif runtime and self.wall() - child.created_at.timestamp() >= runtime:
                self._spawn_end(child.id, self._runtime_exceeded(child))
            elif await self.turns.current(child):
                self._full(child, now, await survey())
            elif child.state == "idle" and now - self.idle_since.setdefault(child.id, now) >= GRACE_S:
                self._spawn_end(child.id, self._finish(child))
        resuming = [child for child in found if child.state == "resuming" and child.id not in self.ending]
        await self.turns.rest(resuming, (await survey())[0] if resuming else {})
        await self.turns.ping_earlier(
            [child for child in found if child.state not in FINAL and await self.turns.current(child)]
        )
        await self.remote.tick()

    def _full(self, child: LocalSession, now: float, survey: tuple[dict[str, Instruction], set[str]]) -> None:
        """A full child that has not ended (`turns.py`): stopped when its parent ended, else the work of an idle one;
        `survey`: the newest instructions and the children whose parent ended (`turns.Turns.survey`)."""
        newest, orphaned = survey
        if child.id in orphaned:
            self._spawn_end(child.id, self.turns.parent_ended(child))
        elif child.state == "idle":
            since = self.idle_since.setdefault(child.id, now)
            # the end of a turn is handled `GRACE_S` after it, also while a person watches; the suspension counts the
            # rest from when the last terminal left the pane (`rested`), never while one is on it
            rested = now - max(since, self.on_pane_at.get(child.id, since))
            if now - since >= GRACE_S and self.turns.due(child, newest.get(child.id), rested):
                self._spawn_end(child.id, self.turns.work(child, newest.get(child.id)))
            elif now - since >= GRACE_S and self.turns.expires(child):
                # its refused turn may wait longer than its unit runs: it waits suspended and is resumed for its next
                # try (`model.retry`); `due` is false here, so an ended turn is handled first
                self._spawn_end(child.id, self.turns.rest_waiting(child))
        elif self.turns.ended_unhandled(child, newest.get(child.id)):
            # a person typed into its pane right after the instruction's turn ended (KONZEPT E-56): the parent is
            # told of its instruction's end now, not when the typed turn ends; or its VM stopped before the end of an
            # instruction its agent did not take was handled
            self._spawn_end(child.id, self.turns.work(child, newest.get(child.id)))

    def _prune(self, watched: set[str]) -> None:
        """Forget children that are no longer watched (ended more than `store.RECENT_S` ago)."""
        for kept in (self.idle_since, self.on_pane_at, self.final_seen, self.texts, self.heads):
            for child_id in [key for key in kept if key not in watched]:
                del kept[child_id]
        self.notified &= watched
        self.turns.prune(watched)

    async def _runtime_exceeded(self, child: LocalSession) -> None:
        async with self.env.transaction() as conn:
            moved = await fail(conn, self.env.outbox, child.id, "runtime_exceeded", at=self.env.at())
        if moved is not None:
            self.line(f"runtime_exceeded child_session_id={child.id}")
            await stop_guest(self.env, child.id)

    async def _finish(self, child: LocalSession) -> None:
        """The first turn of the child ended: `stopped`, or `failed` (`agent_exited`) after a `StopFailure`."""
        async with store_session(self.env.db) as conn:
            ended_by = await results.turn_end(conn, self.env.storage_key, child)
        if ended_by == "StopFailure":
            async with self.env.transaction() as conn:
                moved = await fail(conn, self.env.outbox, child.id, "agent_exited", at=self.env.at())
            self.line(f"turn_failed child_session_id={child.id}")
            if moved is not None:
                await stop_guest(self.env, child.id)
            return
        stopped = await stop_session(self.env, child.id)
        self.line(f"completed child_session_id={child.id} stopped={int(stopped)}")

    async def _ended(self, child: LocalSession) -> None:
        """Ping once per daemon; a child that ended before a restart is pinged again with the same stable ping ID,
        which the guest recognises. Before the ping the result text of a child stopped within its turn is kept
        (`turns.Turns.keep_ended`; tried again each tick while the store failed)."""
        if child.id in self.notified:
            if child.id in self.turns.unkept:
                await self.turns.keep_ended(child)
            return
        if not await self.settled(child):
            return
        # refused for capacity before it started, or withdrawn because its start did not end: the hub's decision, kept
        # with the session (`retries`) - an attempt pings on its own, no end while the hub has not decided, and without
        # an attempt the end counts. A child whose attempt is known here never pings, whatever its own end was: the
        # hub also withdraws a start that already went past its VM, which ends here as a stop.
        async with store_session(reader(self.env.db)) as conn:
            retried = await retries.current(conn, child.id) != child.id
        if retried or retries.attempted(child, self.env.desired):
            self.notified.add(child.id)
            self.line(f"retried child_session_id={child.id}")
            return
        if retries.waits(child, self.env.desired):
            return
        self.notified.add(child.id)
        await self.turns.keep_ended(child)
        await self._notify(child)

    async def _notify(self, child: LocalSession) -> None:
        self.line(f"finished child_session_id={child.id} parent_session_id={child.parent_id} state={child.state}")
        found = await self.turns.final_ping_id(child) if await self.turns.current(child) else None
        await self.notify_parent(child, found)

    async def notify_parent(self, child: LocalSession, found_id: str | None, *, wake: bool = True) -> None:
        """The `subagent.finished` ping for a parent that has not ended, with the ping ID `found_id` (None: the ID per
        child, `ping_id`); `wake` false: it must not wake an idle parent (`FinishedPing.wake`)."""
        parent_id = child.parent_id
        if self.notify is None or parent_id is None:
            return
        async with store_session(self.env.db) as conn:
            parent = await records.get(conn, parent_id)
        if parent is None or parent.state in FINAL:
            return
        try:
            await self.notify(
                self.env.context, FinishedPing(parent_id, child.id, found_id or ping_id(child.id), wake=wake)
            )
        except Exception as exc:
            self.line(f"notify_failed child_session_id={child.id} error={type(exc).__name__}")

    async def loop(self, stopping: asyncio.Event) -> None:
        try:
            while not stopping.is_set():
                self.trigger.clear()
                try:
                    await self.tick()
                except Exception as exc:
                    self.line(f"tick_failed error={type(exc).__name__}")
                await self._wait(stopping)
        finally:
            pending = [*self.ending.values(), *self.following.values(), *self.queries]
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            await self.remote.close()

    async def _wait(self, stopping: asyncio.Event) -> None:
        waiters = {
            asyncio.ensure_future(self.trigger.wait()),
            asyncio.ensure_future(stopping.wait()),
            asyncio.ensure_future(self.sleep(TICK_S)),
        }
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)

    # -- get_subagent_result -------------------------------------------------------------------------------------

    async def view(self, caller: LocalSession, child_id: str) -> dict[str, Any] | None:
        """The `get_subagent_result` result for a child of `caller`, None for anything else (read on the read lane,
        `store.pool.reader`, HOT-40)."""
        async with store_session(reader(self.env.db)) as conn:
            newest = await retries.current(conn, child_id)
            if newest != child_id:
                # the hub's next attempt of a child a device refused for capacity: the answer is the attempt's, under
                # the ID the parent holds (`retries`, SUBAGENT-RETRY)
                found = await self._newest_view(caller, newest, await remote.get(conn, newest))
                return None if found is None else {**found, "session_id": child_id}
            row = await records.get(conn, child_id)
            placed = None if row is not None else await remote.get(conn, child_id)
            if placed is not None:
                return await self.remote.view(caller, placed)  # ADR-631 section 7: a child on another device
            if row is None:
                requested = await store.requested_child(conn, caller.id, child_id)
                return {"session_id": child_id, "state": "requested"} if requested else None
            if row.parent_id != caller.id or row.task_id != caller.task_id:
                return None
            undecided = retries.waits(row, self.env.desired)
            if undecided or retries.attempted(row, self.env.desired):
                # refused for capacity before it started: the hub has not decided yet (a cause that promises no
                # retry), or it tries it again and the attempt is not recorded here yet (`retries`)
                waiting = {"session_id": child_id, "state": "requested"}
                return await retries.explained(
                    conn, caller, waiting, row.failure_reason, row.failure_detail, waiting=True, undecided=undecided
                )
        full = await self.turns.view(row) if await self.turns.current(row) else None
        answer = full if full is not None else await self._former_view(row)
        if answer.get("state") == "working" and row.state in retries.RESTING:
            order = ordered.current(self.env, desired_of(self.env, row))
            async with store_session(reader(self.env.db)) as conn:
                answer = await retries.turn_refused(conn, caller, answer, row, order, now=self.wall())
        if answer.get("state") == "failed":
            single = retries.alone(row, self.env.desired)  # the hub decided no attempt: no other device can take it
            async with store_session(reader(self.env.db)) as conn:
                answer = await retries.explained(
                    conn, caller, answer, row.failure_reason, row.failure_detail, single=single
                )
        return answer

    async def _newest_view(
        self, caller: LocalSession, newest: str, attempt: remote.RemoteChild | None
    ) -> dict[str, Any] | None:
        """`view` of the newest attempt of a chain: on another device (`attempt`), or beside its parent here."""
        return await (self.view(caller, newest) if attempt is None else self.remote.view(caller, attempt))

    async def _former_view(self, row: LocalSession) -> dict[str, Any]:
        """The answer about a child on an older guest (or without instructions): its state, at its end the result."""
        child_id = row.id
        if row.state not in FINAL:
            return {"session_id": child_id, "state": row.state}
        if not await self.settled(row):
            return {"session_id": child_id, "state": "stopping"}
        assert row.ended_at is not None
        finished = time_text(row.ended_at.timestamp())
        if row.state == "failed":
            return {"session_id": child_id, "state": "failed", "finished_at": finished}
        text = self.texts.get(child_id)
        if text is None:
            async with store_session(reader(self.env.db)) as conn:
                text = await results.final_text(conn, self.env.storage_key, row)
            self.texts[child_id] = text
        return {"session_id": child_id, "state": "stopped", "final_text": text, "finished_at": finished}

    async def result(self, call: QueryCall) -> QueryOutcome:
        child_id, wait = call.arguments.get("session_id"), call.arguments.get("wait_seconds", 0)
        valid_wait = isinstance(wait, int) and not isinstance(wait, bool) and 0 <= wait <= MAX_WAIT_S
        known = set(call.arguments) <= {"session_id", "wait_seconds"}
        if not known or not isinstance(child_id, str) or not _UUID_RE.fullmatch(child_id) or not valid_wait:
            return failure("params_invalid", "The arguments do not match the tool.")
        deadline = self.env.clock() + wait
        while True:
            found = await self.view(call.session, child_id)
            if found is None:
                return failure("not_found", NOT_CHILD, target_id=child_id)
            remaining = deadline - self.env.clock()
            if "finished_at" in found:
                return QueryOutcome(result=found, result_count=1, target_id=child_id)
            if remaining <= 0:  # still running: a main session is woken when the turn ends, it need not ask again
                async with store_session(reader(self.env.db)) as conn:  # a read never waits for a writer
                    found = await note.noted(conn, call.session, found, note.SUBAGENT)
                return QueryOutcome(result=found, result_count=1, target_id=child_id)
            await self.sleep(min(WAIT_POLL_S, remaining))

    # -- forwarded reads -----------------------------------------------------------------------------------------

    def spawn_query(
        self,
        vm: VmRow,
        session: LocalSession,
        pending_id: str,
        tool: str,
        arguments: Mapping[str, Any],
        *,
        actor_id: str | None = None,
        requested_at: str | None = None,
    ) -> asyncio.Task[None] | None:
        """Answer a forwarded read instructed by `actor_id` in the background; None for a pending call already taken (a
        journal page read again, or taken by the VM's priority lane first, HOT-46) or a tool without provider (left to
        the guest's timeout, as before any provider existed). `requested_at` (the journal record's time) measures the
        answer for the alarm of slow reads (`sessions.readwatch`)."""
        if pending_id in self.answered:
            return None
        if tool not in self.tools:
            self.line(f"query_unrouted tool={tool} session_id={session.id}")
            return None
        self.answered[pending_id] = None
        while len(self.answered) > PENDING_MEMORY:
            del self.answered[next(iter(self.answered))]
        task = asyncio.ensure_future(
            self._query(vm, session, pending_id, tool, arguments, actor_id=actor_id, requested_at=requested_at)
        )
        self.queries.add(task)
        task.add_done_callback(self.queries.discard)
        return task

    async def _query(
        self,
        vm: VmRow,
        session: LocalSession,
        pending_id: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        actor_id: str | None,
        requested_at: str | None = None,
    ) -> None:
        waiting = waits(tool_name, arguments)
        places = self._enter(session.id, waiting)
        placed = False
        try:
            waited = await self._admit(session.id, places)
            placed = places is not None and waited is not None
            if waited is None:
                self.line(f"query_refused tool={tool_name} session_id={session.id}")
                outcome = failure("unavailable", BUSY_WAITING if waiting else BUSY)
            else:
                checked: Mapping[str, Any] | None = None
                try:
                    reach = await profile_check.reach(reader(self.env.db), session.id, session.parent_id)
                    asked = _shortened(arguments, waited)
                    call = QueryCall(self.env.context, session, tool_name, asked, actor_id, reach)
                    refused = profile_check.read_refusal(reach, tool_name, arguments)
                    outcome = refused if refused is not None else await self.tools[tool_name](call)
                except Exception as exc:
                    self.line(f"query_failed tool={tool_name} error={type(exc).__name__}")
                    outcome = failure("unavailable", "The platform could not answer the read.")
                else:
                    if outcome.error == "params_invalid":
                        self.line(f"query_arguments_refused tool={tool_name} session_id={session.id}")
                    else:
                        checked = arguments
                await self._recorded(session, tool_name, checked, outcome, actor_id)
            await self._answer(vm, pending_id, outcome.answer())
            if requested_at is not None:
                waited = arguments.get("wait_seconds", 0)
                waited = waited if type(waited) is int else 0
                watch_for(self.env).answered(self.env, session, kind=QUERY_KIND, ts=requested_at, waited=waited)
        except Exception as exc:
            self.line(f"query_unanswered tool={tool_name} error={type(exc).__name__}")
        finally:
            self._leave(session.id, places, placed)

    def _enter(self, session_id: str, waiting: bool) -> asyncio.Semaphore | None:
        """Count a read of the session under way: a waiting read (`waits`) against `MAX_WAITING_READS_PER_SESSION`
        (None: it takes no place, HOT-52), any other read in `reading`; then the session's places it waits for."""
        if waiting:
            self.waiting[session_id] += 1
            return None
        self.reading[session_id] += 1
        return self.places.setdefault(session_id, asyncio.Semaphore(MAX_READS_PER_SESSION))

    async def _admit(self, session_id: str, places: asyncio.Semaphore | None) -> float | None:
        """The seconds the read waited for its place, or None when it is refused: a waiting read (`places` None) is
        refused at once beyond `MAX_WAITING_READS_PER_SESSION`, any other read waits for a place (`_place`)."""
        if places is None:
            return 0.0 if self.waiting[session_id] <= MAX_WAITING_READS_PER_SESSION else None
        return await self._place(places)

    def _leave(self, session_id: str, places: asyncio.Semaphore | None, placed: bool) -> None:
        """The end of a read counted by `_enter`: its place given back (`placed`) and the counts of the session."""
        if places is None:
            self.waiting[session_id] -= 1
            if self.waiting[session_id] <= 0:
                del self.waiting[session_id]
            return
        if placed:
            places.release()
        self.reading[session_id] -= 1
        if self.reading[session_id] <= 0:
            # no read of the session holds or awaits a place any more
            del self.reading[session_id]
            self.places.pop(session_id, None)

    @staticmethod
    async def _place(places: asyncio.Semaphore) -> float | None:
        """A place for one read: the seconds it waited for it, or None after `PLACE_WAIT_S` without one (HOT-51
        stage 2: a read waits for a running read of its session to end instead of being refused at once)."""
        if not places.locked():
            await places.acquire()  # a free place: taken at once, no wait to deduct
            return 0.0
        began = asyncio.get_running_loop().time()
        try:
            await asyncio.wait_for(places.acquire(), PLACE_WAIT_S)
        except TimeoutError:
            return None
        return asyncio.get_running_loop().time() - began

    async def _recorded(
        self,
        session: LocalSession,
        tool: str,
        arguments: Mapping[str, Any] | None,
        outcome: QueryOutcome,
        actor_id: str | None,
    ) -> None:
        """`_record` of an answered read, waited for at most `RECORD_WAIT_S` (HOT-46): the read's audit takes the
        device's outbox lock, which every writer holds until its commit, so under load it may queue behind them; then
        the read is answered first and the audit is written when its turn comes (`records`, kept until it ended;
        `query_audit_late`). A failed write is `query_audit_failed`; the read is answered all the same (HOT-40)."""
        task = asyncio.ensure_future(self._record(session, tool, arguments, outcome, actor_id))
        self.records.add(task)
        task.add_done_callback(functools.partial(self._record_done, tool))
        await asyncio.wait({task}, timeout=RECORD_WAIT_S)
        if not task.done():
            self.line(f"query_audit_late tool={tool} session_id={session.id}")

    def _record_done(self, tool: str, task: asyncio.Task[None]) -> None:
        self.records.discard(task)
        error = None if task.cancelled() else task.exception()
        if error is not None:
            self.line(f"query_audit_failed tool={tool} error={type(error).__name__}")

    async def _record(
        self,
        session: LocalSession,
        tool: str,
        arguments: Mapping[str, Any] | None,
        outcome: QueryOutcome,
        actor_id: str | None,
    ) -> None:
        """`read.session.<tool>` audit and - for `arguments` the tool checked, else none - `platform.read` event of an
        answered read (local storage first).

        The event's `ref` is the read target (04-crypto.md section 4.3: the hub refuses an empty one), the audited
        target ID - a UUID, as the header contract requires: the tools name checked IDs or scope IDs, else the session.
        The audit detail also names the workgroup read (`read_wg_id`, null on the organization level) and the person of
        the turn (`triggered_by`, null when unknown; ADR-089 section 4, for the audit only, ADR-636). Written on the
        read lane (`SessionEnv.read_transaction`, HOT-40): a read never waits for a connection of the writers; when the
        write fails the read is answered all the same (`query_audit_failed`).
        """
        at = self.env.at()
        target = outcome.target_id or session.id
        audit = {
            "action": f"read.session.{tool}",
            "result": outcome.audit_result,
            "task_id": session.task_id,
            "session_id": session.id,
            "target_kind": outcome.target_kind,
            "target_id": target,
            "detail": {
                "result_count": outcome.result_count,
                "read_wg_id": outcome.read_wg_id,
                "triggered_by": actor_id,
            },
        }
        async with self.env.read_transaction() as conn:
            if arguments is not None:
                read = {"tool": tool, "arguments": dict(arguments), "result_count": outcome.result_count}
                await session_event(conn, self.env.outbox, session, kind="platform.read", body=read, ts=at, ref=target)
            await self.env.outbox.enqueue(conn, "audit", audit)

    async def _answer(self, vm: VmRow, pending_id: str, answer: Mapping[str, Any]) -> None:
        for attempt in range(ANSWER_ATTEMPTS):
            try:
                async with await self.env.client(vm) as client:
                    await client.answer_pending(pending_id, answer)
                return
            except GuestRefused as exc:
                self.line(f"answer_refused pending_id={pending_id} error={exc.error}")
                return
            except (GuestError, RunnerError) as exc:
                self.line(f"answer_failed pending_id={pending_id} attempt={attempt + 1} error={exc.code}")
                if attempt + 1 < ANSWER_ATTEMPTS:
                    await self.sleep(ANSWER_BACKOFF_S * 2**attempt)

    # -- reconcile -----------------------------------------------------------------------------------------------

    async def reconcile(self, desired: Iterable[Desired], book: Any) -> None:
        assigned = set(book.assignments())
        wanted = {item.session_id: item for item in desired if item.depth > 0}
        async with store_session(self.env.db) as conn:
            local = [session for session in await records.listed(conn) if session.depth > 0]
            known = await records.known_ids(conn, list(wanted))
            busy = await store.busy_tasks(conn)
            starting = await store.starting_children(conn)
            recorded = await records.known_ids(conn, list(self.specs))
        local_ids = {session.id for session in local}
        self._forget_ended(recorded, {session.id: session.state for session in local})
        placed = remote.placed(self.env.desired)
        keeping = remote.ends_keeping_jobs(self.env.desired)
        begun = {session.id for session in local if session.state == "stopping"}
        for item in wanted.values():
            if (item.org_id, item.wg_id) not in assigned or self._placed(item, placed, known):
                continue
            if item.state == "requested" and item.session_id not in known:
                if item.task_id not in busy and item.session_id not in self.specs:
                    await self.orphan(item)
            elif item.state == "stopping" and item.session_id in local_ids:
                self._end_listed(item.session_id, keeps=item.session_id in keeping - begun)
            elif (
                item.state not in NO_LOCAL
                and item.session_id not in known
                and item.session_id not in self.specs
                and item.task_id not in busy
            ):
                # the store was wiped: recorded and ended like a main session (NA-06), the parent is pinged by `tick`
                await self.service.store_lost(item)
        for session in local:
            if session.id in self.service.tasks or session.id in self.ending:
                continue
            if session.id not in wanted:
                # a child started after the hub's answer was fetched is not listed yet (a stale desired state)
                if self.wall() - session.created_at.timestamp() >= FRESH_S:
                    self.service.schedule_stop(session.id)
            elif (session.org_id, session.wg_id) not in assigned:
                self.service.schedule_stop(session.id, "unassigned")
            elif session.state in INTERRUPTED and session.id not in starting:
                await self._interrupted(session)
        await self.stop_left()
        await self.remote.reconcile(self.env.desired)

    def _end_listed(self, child_id: str, *, keeps: bool) -> None:
        """Carry out the end of a child the hub lists `stopping`: at once, or - `keeps`: the hub orders that this end
        ends no running job, and no stop of the child began - with the look at its jobs (`turns.Turns.end_ordered`), in
        the background like every end of this controller; nothing while a start, a stop or an end of the child runs."""
        if not keeps:
            self.service.schedule_stop(child_id)
        elif child_id not in self.service.tasks and child_id not in self.ending:
            self._spawn_end(child_id, self.turns.end_ordered(child_id))

    async def stop_left(self) -> None:
        """Stop in their guest the children that ended while their VM did not run, now that it runs again
        (`store.guest_stops_owed`, `sessions.stop.OWED`): the runner recorded their end without asking a guest, so the
        guest still holds each one as it was and its cleanup, which removes ended sessions only, never takes its user,
        its directories and its transcript. In the background, one stop per child at a time."""
        async with store_session(self.env.db) as conn:
            owed = await store.guest_stops_owed(conn)
        for child_id, vm_id in owed:
            if child_id not in self.ending:
                self._spawn_end(child_id, self._stop_left(child_id, vm_id))

    async def _stop_left(self, child_id: str, vm_id: str) -> None:
        """One stop of `stop_left`. A guest that ended the session, or does not know it, owes nothing any more; a VM
        that stopped again and a guest that does not answer or refuses are asked again by the next reconcile."""
        if await stop_guest(self.env, child_id, vm_id) != "stopped":
            return
        async with self.env.transaction() as conn:
            await store.guest_stopped(conn, child_id)
        self.line(f"guest_left_stopped child_session_id={child_id} vm_id={vm_id}")

    def _placed(self, item: Desired, placed: Mapping[str, list[remote.ChildPrompt]], known: set[str]) -> bool:
        """A child the hub placed here itself, for a parent on another device (ADR-631 section 7) or beside its parent
        (ADR-2928): its start or its listed
        instructions (`remote.Remote.place`); True while it is not started yet, so no other step of the reconcile
        takes it for an orphan."""
        if item.session_id not in placed or item.state in remote.ENDING:
            return False
        if item.session_id not in known:
            if item.state != "requested":
                return False
            if ending(self.env.context):
                return True  # the next daemon starts it: a start begun now would be cut off
            self.remote.place(item, placed[item.session_id], known=False)
            return True
        if placed[item.session_id]:
            self.remote.place(item, placed[item.session_id], known=True)
        return False

    def _forget_ended(self, recorded: Iterable[str], states: Mapping[str, str]) -> None:
        """Drop the kept requests (`forget_started`) of recorded children past their start - working, idle, suspended or
        ended (`states` holds the children that have not ended). A child still in a start state keeps it: `states` was
        read before an await, and its start may have reached `agent_starting` meanwhile (review of ADR-364 addendum 1);
        one interrupted there is failed by this reconcile and dropped the next time."""
        for sid in [sid for sid in recorded if sid not in self.service.tasks and states.get(sid) not in START_CHAIN]:
            self.specs.pop(sid, None)

    async def orphan(self, item: Desired) -> None:
        """A child the hub created that this device never started (its request ended before the start)."""
        async with self.env.transaction() as conn:
            created = await records.insert(
                conn,
                session_id=item.session_id,
                task_id=item.task_id,
                org_id=item.org_id,
                wg_id=item.wg_id,
                parent_id=item.parent_session_id,
                depth=item.depth,
                owner_id=item.owner_id,
                created_at=datetime.fromtimestamp(self.wall(), UTC),
            )
            if created:
                await fail(conn, self.env.outbox, item.session_id, ORPHAN_REASON, at=self.env.at())
        self.line(f"orphan child_session_id={item.session_id} recorded={int(created)}")

    async def _interrupted(self, session: LocalSession) -> None:
        async with self.env.transaction() as conn:
            await fail(conn, self.env.outbox, session.id, "device_shutdown", at=self.env.at())
        self.line(f"start_interrupted child_session_id={session.id}")
        if session.vm_id is not None:
            self._spawn_end(session.id, self._stop_guest(session.id))

    async def _stop_guest(self, session_id: str) -> None:
        await stop_guest(self.env, session_id)


# -- production wiring -------------------------------------------------------------------------------------------


def existing(context: Any) -> Subagents | None:
    found = getattr(context, ATTRIBUTE, None)
    return found if isinstance(found, Subagents) else None


def install(context: Any, controller: Subagents) -> Subagents:
    setattr(context, ATTRIBUTE, controller)
    return controller


def controller_for(context: Any) -> Subagents | None:
    """The controller of this daemon over the session area's collaborators; None while the device is not enrolled."""
    found = existing(context)
    if found is not None:
        return found
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points

    service = service_for(context)
    if service is None:
        return None
    package = context.host.package
    built = Subagents(
        service.env,
        service,
        notify=finished_notifier(package),
        tools=query_tools(package),
        sleep=context.host.sleep,
        idle_seconds=lambda: float(context.config.session_idle_seconds),
    )
    return install(context, built)
