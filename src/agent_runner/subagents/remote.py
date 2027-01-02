"""Children that run on another device than their parent (ADR-631 section 7, contracts/changes/ADR-631.md).

The hub may place the child of a `subagent.request` on another device with room (its registration answers
`child_elsewhere`). Both devices then reach the child through the hub instead of locally:

**On the parent's device** the child is a `runner.remote_child` row (`record`, written with the hub's decision), never
a `runner.session` row: the reconcile, the tick, `Turns` and the views of local children work on session rows only and
never stop, suspend, read or report it.

- `subagent.request` (`start`): the request is the child's first instruction (`turns.Turns.record_request`); the
  operation succeeds with `{session_id}` once the hub lists the child started (any state but `requested`) and fails
  (`upstream_error`) once it lists it `failed` or ended - with the sentence that names the task owner's setting for
  subagents when the hub lists the failed child with `setting_failure` (`orders.listed_setting_failure`, ADR-1032
  section 3: no model access serves the model the child took from that setting), else with `START_FAILED`.
- `subagent.instruct` (`instruct`): the instruction is recorded, routed to the hub (outbox item `child_prompt`, step
  `routed`) and waits until the hub lists it as accepted by the child's device (`remote_children[].accepted` of the
  device state); then it counts as handed over and the result is `{session_id, instruction_id}` - once. When the
  child's device refuses it (step `refused` with its code, listed in `remote_children[].refused`), the operation fails
  with that code and the text of a refusal of a local child (`REFUSED` of `texts`, shared with `turns`); a child that
  ended meanwhile fails it `not_found`. After a restart of the daemon it goes on in the same way (`resumed`), once the
  first device state arrived.
- `subagent.stop` (`stop`): routed the same way; the hub stops the child; the result is `{session_id, state}` once the
  hub lists it `stopping` or ended.
- The state of each child comes from `remote_children` (`reconcile`); a child no longer listed is ended (`stopped`: the
  hub's final state is not listed any more). Its end settles like the end of a turn (`_end_settled`; a `failed` child
  has no final text and needs none): until then `get_subagent_result` answers it `stopping`, then its final state with
  the last message of its last turn, and the parent gets its `subagent.finished` ping then, once, with the stable ping
  ID of its newest instruction (`tick`). A daemon that starts takes up the end pings of the children that ended within
  `store.RECENT_S` and pings again the turns of live children that ended within it (`_restore`), as a local child that
  ended before a restart is pinged again with the same ID. An hour
  after its end (`MAX_ENDED_AGE`) its kept events are dropped, its small row stays (one per child, like
  `runner.session`), so `get_subagent_result` keeps answering its final state, with the result text kept with the
  instruction when its turn closed (`results.keep`, ADR-088 amendment PR-5819), and with an empty `final_text` only
  for a turn that ended without a message or was never closed here. Its
  `session.output` events and its marks (`session.status`, `MARK`) reach this device through the inbox (`keep`, the
  consumer of this area) and are kept as received, in the child's event order (`scope_seq`). The child's device marks
  the start of each instruction's turn (`MARK_REASON`, `mark_accepted`) and, where it ends that turn itself
  (`instructions.turn_ended`), its end (`END_REASON`, `mark_ended`); the end mark naming the instruction above its
  start mark ends that instruction's turn (`turn_end_of`). A `Stop` or `StopFailure` of the child ends nothing here:
  a turn a retryable model error ended (`StopFailure` with a `stop_error` of `model.retry.retryable`) is continued on
  the child's device and stays the instruction's turn until the continued turn ends (`model.retry`, `session_state`);
  when the retry is given up, the child's device ends the turn with its end mark and fails the child. The turn is
  closed and the parent pinged `subagent.finished` with the ping ID of the instruction only once that end settled
  (`tick`, `_settled`): the outputs of the turn's last message may follow its end, as transcript records follow the
  end of a local child's turn. Until then `get_subagent_result` (`view`) answers the turn as running, but a child the
  hub lists `idle` or `suspended` before that end mark as `idle` with the cause and the beginning of the `wait` the hub
  names, and as `unknown` without one (ADR-4686, `retries.rests_elsewhere`); after the end settled like for a
  local child, the final text opened from the kept outputs of that turn: its last message by the child's own order
  and below the turn ceiling the end mark names, kept on the instruction when the turn closed (`turn_message`,
  `instructions.result_message`), so a turn a person typed into the child's pane, during the turn or afterwards, is
  not the instruction's result (KONZEPT E-56).

**On the child's device** the hub lists the child with `parent_elsewhere` and its instructions this device has neither
accepted nor refused yet while their operation is `accepted` or `executing` (`child_prompts`). Their text is the
parent's sealed `operation.params` event, which the inbox keeps (`keep`, `runner.child_params`); an instruction is
taken only when the hub lists it for that child, the event names the child's parent as its session and the operation
as its `ref`, and its type is `subagent.request` (only as the first, starting the child) or `subagent.instruct` for
exactly that child.

- `place` starts a listed child that is still `requested` with its request, as `start_child` does for a local child
  (`controller.Subagents.specs`, so its amender takes it, kept until its agent started: `forget_started`), and answers
  step `accepted` once the start ran. A child whose request named no model and whose task has none starts bound to
  its parent's family and model (ADR-791 section 2), which the hub lists as its `binding`
  (`agent_hub.sessions.device_state`), as the hub binds a local child to its parent's (ADR-818 section 11); one whose
  request named a model starts with the model the hub decided for it (`decided_model`): towards a hub that decides the
  model access (`orders.obeys`) the model its entry lists. A required one - the hub's `session.requested_model`, which
  names the request's model or the one the hub put in its place (the base's model of Review 2, ADR-1882 amendment of
  2026-12-23) - drops the listed binding, also one to that model, as a local child with a model of its own
  (`prompts.resume.requested`); one that is not required, or none, replaces a model its provider retired while the
  child waited for a device. Only towards an older hub the request's own counts, as a required model.
- `_deliver` gives the child the further instructions one per turn, under the child's lock, with the sender line of
  the parent (`turns.Turns.hand_over_waiting`), and answers step `accepted` for each, or step `refused` with the code
  of a hand-over that failed for good (a retryable failure is tried again at the next reconcile), or with
  `MISSING_CODE` for an instruction whose params this device does not hold within the bounds of a missing request
  (`_late`). A kept params event the hub still lists is never dropped (`KEEP_PARAMS`).
- An answer (`accepted`, `refused`) is written once while the outbox still holds it (`_answer`, `_under_way`): the hub
  lists an instruction until it has the answer, and behind a backlog that takes many device states. Without this each of
  them wrote the answer again, behind the same backlog. An instruction the hub still lists once it has the answer is
  handed over again as before.
- `report_jobs` tells the hub with every change whether a job runs in one of the child's work VMs or in one of a session
  below it on this device (`jobs` of a `session_transition` of its current state; ADR-631 section 5: such a job runs on
  after the turn, and the hub counts the child as keeping its parent's task until it ends, also while it is idle; it
  names the job to the devices of the sessions above as well, `jobs_below`). A job from before a restart of the daemon
  counts as well: the work VMs are asked for it.
- Everything else - turns, the suspension of an idle child, its runtime, its end when the hub lists it `stopping` - is
  the local machinery of a child (`controller.py`, `turns.py`). A child's turn that waits for a work VM is never cut
  (ADR-631 section 5): a release request names main sessions only.

**Beside its parent** (ADR-2928): a child that waited for a device - since its registration, or as the next attempt of
a refused or withdrawn child - may be placed on its parent's own device like on every other one. This device announces
it (`BESIDE`, `sync.ws.FEATURES`), and the hub lists the child in `sessions` with `child_prompts` and without
`parent_elsewhere`. It starts exactly like a child of a parent elsewhere (`place`), only that the request is this
device's own operation (`own_params`). From its session row on it is a local child: its `runner.remote_child` row keeps
the chain of its attempts and nothing else (`NOT_HERE`), and an executor that was waiting for the hub's listing goes on
on the local way (`start`, `instruct`, `stop`).

**Only with a hub that sends `capacity_move`** (`moving`; contracts/changes/ADR-631.md: a runner sends none of the parts
of ADR-631 to another hub): without it no item `child_prompt` is sent (`subagent.instruct` and `subagent.stop` of a
remote child fail `upstream_error`), no listed child is started or given instructions (`place`), no `jobs` are reported
and no `operation.params` of other devices are kept (`keep`).
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from agent_runner import taskseal
from agent_runner.crypto.encoding import b64u_decode, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.event import open_event
from agent_runner.inbox.dispatch import VerifiedEvent
from agent_runner.model import orders
from agent_runner.operations import records as operation_records
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session as store_session
from agent_runner.orgs.keys import load_scope_key
from agent_runner.prompts import retention as prompt_retention
from agent_runner.prompts.resume import requested as requested_model
from agent_runner.selfcheck.check import ending
from agent_runner.sessions import records
from agent_runner.sessions.desired import Desired
from agent_runner.sessions.events import session_event
from agent_runner.sessions.records import FINAL, START_CHAIN, LocalSession, time_text
from agent_runner.store.pool import reader
from agent_runner.subagents import instructions, results, retries, store
from agent_runner.subagents.extensions import FinishedPing
from agent_runner.subagents.texts import ENDED, NOT_CHILD, REFUSED
from agent_runner.sync import outbox
from agent_runner.sync.outbox import order_lock

if TYPE_CHECKING:
    from agent_runner.workvm.manager import WorkVms  # the work VM area is optional here

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
ITEM = "child_prompt"
FEATURE = "wait.self_pull"
"""The device feature this runner announces (`sync.ws.FEATURES`): `_settled` and `_late` ask for their own pull, so the
hub leaves out the `events` hint of a kind no device consumes for this device (ADR-1191,
`agent_hub.device.features.SELF_PULL`)."""
BESIDE = "subagent.beside"
"""The device feature this runner announces (`sync.ws.FEATURES`): it starts a child the hub placed on its parent's own
device after the registration (module docstring)."""
ROUTED = "routed"
ACCEPTED = "accepted"
REFUSED_STEP = "refused"
REQUEST = "subagent.request"
INSTRUCT = "subagent.instruct"
PARAM_TYPES = frozenset({REQUEST, INSTRUCT})
MARK = "session.status"
"""The kind of the mark with which the child's device names the instruction a turn of a placed child began with
(`mark_accepted`): `{state: "working", reason: "instruction_accepted", details: {instruction_id}}`, in the child's own
event order (the existing body of `session.status`; the chat of the web shows no row for it, nor for the end mark
`END_REASON`, `web/src/core/chat/timeline.ts` `INSTRUCTION_MARKS`)."""
MARK_REASON = "instruction_accepted"
END_REASON = "instruction_ended"
"""The reason of the mark with which the child's device names an instruction whose turn it ended (`mark_ended`):
`{state: "idle", reason: "instruction_ended", details: {instruction_id, turn_ceiling?}}`, in the child's own event
order, written where the child's device ends the turn (`instructions.turn_ended`): never for a turn a retryable model
error ended while the platform continues it (`model.retry`). `turn_ceiling` is the transcript turn of a prompt the
child accepted during the instruction's turn (`instructions.ceiling`): no part of the instruction's result."""
NO_ANSWER = 1
"""The `turn_ceiling` of an instruction the agent did not take (`session_state`): transcript turns count from 1, so no
message is its result, neither one of the turn before nor of one typed into the pane later. When the agent takes it
after all, a second start mark follows, and the newest start mark of an instruction counts."""
MARK_REASONS = frozenset({MARK_REASON, END_REASON})
EVENT_KINDS = frozenset({"session.output", MARK})
ENDING = FINAL | {"stopping"}
SUSPENDED = frozenset({"suspended", "resuming"})
KEEP_PARAMS = timedelta(seconds=prompt_retention.RETAIN_S)
"""Kept `operation.params` events of other devices are dropped after this time - never one the hub still lists in the
`child_prompts` of a child placed here (`reconcile`): an instruction may wait longer than this for its turn. The
window of the received sealed prompt events (`prompts.retention.RETAIN_S`, a day), which keeps them as long once they
are no longer needed: an instruction is a prompt routed to a child."""
MAX_ENDED_AGE = timedelta(seconds=outbox.RETAIN_S)
"""On the parent's device the kept events (`runner.remote_child_event`) of a remote child that ended longer ago than
this are dropped (`reconcile`); its `runner.remote_child` row stays, one small row per child like `runner.session`, so
`get_subagent_result` answers its final state for good and `store.counts` keeps counting it. As long as the outbox
keeps the event items of a local child (`sync.outbox.RETAIN_S`, an hour, ADR-038) and as long as the hub lists an ended
child (`agent_hub.operations.remote.RECENT`). The result text of a turn stays readable after that: it is kept with its
instruction (`results.keep`) when its turn is closed, and at the latest when these events are dropped
(`keep_dropped`)."""
MISSING_CODE = "timeout"
"""The code of step `refused` for a listed instruction whose `operation.params` this device does not hold within the
bounds of a missing request (`PARAMS_WAIT_S` after a drained pull, `PARAMS_CEILING_S`): it never arrived, or it was
dropped before the hub listed it; the instruction can never be handed over."""
PARAMS_WAIT_S = 600.0
"""How long the device of a child placed for a parent on another device waits for the parent's `operation.params` of
the request (the inbox normally has it within seconds; 600 s is the hub's own bound for a session that does not move,
`agent_hub.failover.watchdog`): then it fails the child `agent_start_failed` (`ORPHAN_REASON`), which releases the
hub's booking and fails the parent's `subagent.request`. Its clock starts only once a pull after the first sight drained
the workgroup's scope (`inbox.pull.Inbox.drained`), so a device that catches up on a long inbox never fails a child
whose request is still on its way."""
PARAMS_CEILING_S = 6 * PARAMS_WAIT_S
"""The outer bound from the first sight of such a child, whether or not the scope ever drained: a scope that never
drains - its store refuses every page (blocked), or the hub keeps answering `more` - would otherwise keep the child
`requested`, the hub's booking held and the parent's request open for good. 3600 s is six times `PARAMS_WAIT_S`: room
for a long catching-up before the 600 s wait, and short enough that the parent learns of the failure within the hour."""
START_FAILED = (
    "The subagent could not start on the device it was placed on (agent_start_failed: its instruction did not reach"
    " that device in time, or its start failed there)."
)
NO_MOVE = "This device routes no instruction to a subagent on another device now (the hub sends no capacity_move)."
COLUMNS = (
    "session_id::text AS session_id, parent_id::text AS parent_id, task_id::text AS task_id, org_id::text AS org_id,"
    " wg_id::text AS wg_id, operation_id::text AS operation_id, created_at, state, ended_at"
)


@dataclass(frozen=True)
class RemoteChild:
    """A child of a session of this device that runs on another device (`runner.remote_child`)."""

    session_id: str
    parent_id: str
    task_id: str
    org_id: str
    wg_id: str
    operation_id: str
    created_at: datetime
    state: str
    ended_at: datetime | None


@dataclass(frozen=True)
class ChildPrompt:
    """An instruction the hub lists for a child placed on this device (`child_prompts`)."""

    operation_id: str
    params_event_id: str
    triggered_by: str | None


@dataclass(frozen=True)
class _Op:
    """What `turns.Turns.hand_over_waiting` needs of an operation: its ID (the prompt ID) and its acting user."""

    id: str
    actor_id: str | None


# -- the device state -----------------------------------------------------------------------------------------------


def moving(desired: Mapping[str, Any] | None) -> bool:
    """Whether the hub sends `capacity_move` (contracts/changes/ADR-631.md). The runner takes it as its sign that the
    hub accepts the item `child_prompt` and the field `jobs` and may place children elsewhere; the hub of this tree
    always sends it (ADR-1284, `agent_hub.capacity.device_state`). Without it (an older hub) this area sends the hub
    none of them, starts no child for a parent elsewhere and keeps no `operation.params` of other devices."""
    return isinstance((desired or {}).get("capacity_move"), Mapping)


def listing(desired: Mapping[str, Any] | None) -> dict[str, Mapping[str, Any]]:
    """`remote_children` of the device state by child (an older hub sends none)."""
    found = (desired or {}).get("remote_children")
    if not isinstance(found, list):
        return {}
    return {str(item["session_id"]): item for item in found if isinstance(item, Mapping) and "session_id" in item}


def placed(desired: Mapping[str, Any] | None) -> dict[str, list[ChildPrompt]]:
    """The children the hub placed here itself with the instructions it lists for them (`child_prompts`, oldest first):
    those of a parent on another device (`parent_elsewhere`), and those it placed beside their parent after their
    registration (ADR-2928), which carry `child_prompts` alone and only while one of them is open."""
    found: dict[str, list[ChildPrompt]] = {}
    sessions = (desired or {}).get("sessions")
    for item in sessions if isinstance(sessions, list) else []:
        if not isinstance(item, Mapping) or not (item.get("parent_elsewhere") is True or "child_prompts" in item):
            continue
        found[str(item["session_id"])] = [
            ChildPrompt(str(entry["operation_id"]), str(entry["params_event_id"]), entry.get("triggered_by"))
            for entry in item.get("child_prompts", [])
        ]
    return found


def listed_here(desired: Mapping[str, Any] | None, *, apart: bool = False) -> set[str]:
    """The sessions the hub lists for this device; with `apart` only the children whose parent runs on another one."""
    sessions = (desired or {}).get("sessions")
    return {
        str(item["session_id"])
        for item in (sessions if isinstance(sessions, list) else [])
        if isinstance(item, Mapping) and "session_id" in item and (not apart or item.get("parent_elsewhere") is True)
    }


def parents_rest(desired: Mapping[str, Any] | None) -> set[str]:
    """The suspended children the hub lists with `parent_rests` (ADR-093 addendum PR-4761): their parent and every
    ancestor rest and nothing waits for them, wherever they run. An older hub names none."""
    sessions = (desired or {}).get("sessions")
    return {
        str(item["session_id"])
        for item in (sessions if isinstance(sessions, list) else [])
        if isinstance(item, Mapping) and item.get("parent_rests") is True
    }


def jobs_below(desired: Mapping[str, Any] | None) -> set[str]:
    """The suspended children the hub lists with `jobs_below` (ADR-093 addendum PR-5503): a job runs for a session at
    some depth below them, wherever it runs. An older hub names none."""
    sessions = (desired or {}).get("sessions")
    return {
        str(item["session_id"])
        for item in (sessions if isinstance(sessions, list) else [])
        if isinstance(item, Mapping) and item.get("jobs_below") is True
    }


def ends_keeping_jobs(desired: Mapping[str, Any] | None) -> set[str]:
    """The `stopping` children the hub lists with `end_keeps_jobs` (ADR-088 amendment PR-5819): it ends them because
    their job is done, and that end ends no running job (`turns.Turns.end_ordered`). An older hub names none, and so
    does every other stop: those are carried out at once."""
    sessions = (desired or {}).get("sessions")
    return {
        str(item["session_id"])
        for item in (sessions if isinstance(sessions, list) else [])
        if isinstance(item, Mapping)
        and "session_id" in item
        and item.get("state") == "stopping"
        and item.get("end_keeps_jobs") is True
    }


def chains(desired: Mapping[str, Any] | None) -> dict[str, str]:
    """The children placed here that are the hub's next attempt of a refused child, with the first child of their chain
    (`retry_of` of the child in `sessions`, SUBAGENT-RETRY)."""
    sessions = (desired or {}).get("sessions")
    return {
        str(item["session_id"]): str(item["retry_of"])
        for item in (sessions if isinstance(sessions, list) else [])
        if isinstance(item, Mapping) and isinstance(item.get("retry_of"), str)
    }


def decided_model(desired: Mapping[str, Any] | None, item: Desired, model: object) -> Desired:
    """The entry `item` of a child placed here with the model it starts on, when its request named `model` (its
    `model_id`); unchanged for a request that named none. Towards a hub that decides the model access (`orders.obeys`)
    the entry's own model counts, never the request's (rule E-76): a required one is the model the hub decided for the
    request (`session.requested_model`: the request's, or the one the hub put in its place, the base's model of
    Review 2, ADR-1882 amendment of 2026-12-23) and drops a listed binding; one that is not required, or none - the
    program's default -, stands in place of a model its provider retired since the request. The request's own model
    counts only towards an older hub."""
    if not isinstance(model, str) or not model:
        return item
    if not orders.obeys(desired):
        return requested_model(item, model)
    return requested_model(item, item.model_id_pref) if item.model_required and item.model_id_pref else item


def with_jobs(desired: Mapping[str, Any] | None) -> set[str]:
    """The children placed here that the hub lists with a job running (`jobs` of the child in `sessions`)."""
    sessions = (desired or {}).get("sessions")
    return {
        str(item["session_id"])
        for item in (sessions if isinstance(sessions, list) else [])
        if isinstance(item, Mapping) and item.get("parent_elsewhere") is True and item.get("jobs") is True
    }


# -- the store ------------------------------------------------------------------------------------------------------


async def record(conn: AsyncConnection[Any], op: Any, child_id: str, at: datetime) -> None:
    """The child of the accepted `subagent.request` `op` runs on another device (the hub's `child_elsewhere`), known
    since `at` (the device's wall clock)."""
    await conn.execute(
        "INSERT INTO runner.remote_child (session_id, parent_id, task_id, org_id, wg_id, operation_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (session_id) DO NOTHING",
        (child_id, op.session_id, op.task_id, op.org_id, op.wg_id, op.id, at),
    )


NOT_HERE = "NOT EXISTS (SELECT 1 FROM runner.session s WHERE s.id = remote_child.session_id)"
"""SQL over `runner.remote_child`: the child has no session row here. One the hub placed beside its parent after its
registration (ADR-2928) gets one when it starts and is a local child from then on; its row keeps its chain
(`retries.current`)."""


async def get(conn: AsyncConnection[Any], child_id: str) -> RemoteChild | None:
    """The child while it runs on another device, or waits for one (`NOT_HERE`)."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(f"SELECT {COLUMNS} FROM runner.remote_child WHERE session_id = %s AND {NOT_HERE}", (child_id,))
    row = await cursor.fetchone()
    return None if row is None else RemoteChild(**row)


async def recorded(conn: AsyncConnection[Any], child_id: str) -> RemoteChild | None:
    """The child's row, also once it is a session here."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(f"SELECT {COLUMNS} FROM runner.remote_child WHERE session_id = %s", (child_id,))
    row = await cursor.fetchone()
    return None if row is None else RemoteChild(**row)


async def live(conn: AsyncConnection[Any]) -> list[RemoteChild]:
    """The remote children that have not ended, oldest first."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        f"SELECT {COLUMNS} FROM runner.remote_child WHERE ended_at IS NULL AND {NOT_HERE}"
        " ORDER BY created_at, session_id"
    )
    return [RemoteChild(**row) for row in await cursor.fetchall()]


async def keep(context: Any, conn: AsyncConnection[Any], event: VerifiedEvent) -> None:
    """The inbox consumer of this area (module docstring): the `operation.params` of a subagent request or instruction
    of another device, and the outputs and the turn marks (`MARK_REASONS`) of a remote child of this device, kept as
    received with the author's verified signing key. The `operation.params` only while the hub sends `capacity_move`
    (`moving`): the runner's sign that the hub may place a child on this device (the hub of this tree always does,
    ADR-1284)."""
    from agent_runner.subagents.controller import existing  # noqa: PLC0415 - the controller imports this module

    header = event.header
    lh = header["lh"]
    assert isinstance(lh, int)
    if event.kind == "operation.params":
        controller = existing(context)
        if event.body.get("type") not in PARAM_TYPES or controller is None or not moving(controller.env.desired):
            return
        await conn.execute(
            "INSERT INTO runner.child_params (operation_id, event_id, org_id, wg_id, session_id, author_sig, sealed)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (event_id) DO NOTHING",
            (
                header["ref"],
                event.event_id,
                event.org_id,
                event.scope_id,
                header["session"],
                book_for(context).author_sig(event.org_id, lh, event.author),
                Jsonb(taskseal.wrap_event(event.sealed)),  # the task's key as well (ADR-776 section 2a)
            ),
        )
        return
    child = await get(conn, str(header["session"])) if event.kind in EVENT_KINDS else None
    if child is None:
        return  # no event of a remote child of this device (a hook ends no turn here: `turn_end_of`)
    reason = event.body.get("reason") if event.kind == MARK else None
    details = event.body.get("details") if event.kind == MARK else None
    named = details.get("instruction_id") if isinstance(details, Mapping) else None
    if event.kind == MARK and not (reason in MARK_REASONS and isinstance(named, str) and UUID_RE.fullmatch(named)):
        return  # another status of the child: no mark
    await conn.execute(
        "INSERT INTO runner.remote_child_event (event_id, session_id, kind, turn_end, instruction_id, scope_seq,"
        " author_sig, sealed) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (event_id) DO NOTHING",
        (
            event.event_id,
            child.session_id,
            event.kind,
            END_REASON if reason == END_REASON else None,
            named,
            event.scope_seq,
            book_for(context).author_sig(event.org_id, lh, event.author),
            Jsonb(taskseal.wrap_event(event.sealed)),  # the task's key as well (ADR-776 section 2a)
        ),
    )


async def mark_accepted(env: Any, conn: AsyncConnection[Any], session: LocalSession, prompt_id: str) -> None:
    """On the child's device, in the journal transaction of `prompt_accepted`: a turn of a child whose parent runs on
    another device began with the instruction `prompt_id` (an operation ID); written as the event `MARK` of the child
    before every later event of that turn, so the parent's device matches the turn's end by the child's own order
    (`turn_end_of`). Called only for an instruction of the child that awaited this acceptance (`session_state`); a child
    of a local parent gets none."""
    if not await _parent_elsewhere(conn, session):
        return
    body = {"state": "working", "reason": MARK_REASON, "details": {"instruction_id": prompt_id}}
    await session_event(conn, env.outbox, session, kind=MARK, body=body, ts=env.at())


async def mark_ended(
    env: Any, conn: AsyncConnection[Any], session: LocalSession, ended: list[tuple[str, int | None]]
) -> None:
    """On the child's device, in the transaction that ended the turn of the instructions `ended` (`(operation_id,
    turn_ceiling)` of `instructions.turn_ended`: `session_state` at a turn end the platform does not continue,
    `model.retry` when it gives a turn up): for a child whose parent runs on another device the event `MARK` with
    `END_REASON` for each, after every event of that turn so far, so the parent's device closes the turn exactly where
    this device ended it (`turn_end_of`) - never at a `StopFailure` the platform continues. A child of a local parent
    gets none."""
    if not ended or not await _parent_elsewhere(conn, session):
        return
    for instruction_id, ceiling in ended:
        details: dict[str, Any] = {"instruction_id": instruction_id}
        if ceiling is not None:
            details["turn_ceiling"] = ceiling
        body = {"state": "idle", "reason": END_REASON, "details": details}
        await session_event(conn, env.outbox, session, kind=MARK, body=body, ts=env.at())


async def _parent_elsewhere(conn: AsyncConnection[Any], session: LocalSession) -> bool:
    """The session is a child whose parent runs on another device (no session row of its parent here)."""
    return session.parent_id is not None and await records.get(conn, session.parent_id) is None


UNREADABLE = (CryptoError, AttributeError, KeyError, TypeError, ValueError)
"""What opening a kept event or reading its body raises when it is not what it should be (it is then skipped)."""


async def _open(conn: AsyncConnection[Any], storage_key: bytes, wg_id: str, sealed: Any, sig: str) -> Any:
    """A kept event opened into memory with the task's key (`taskseal.unwrap_event`: a copy of a task is kept with
    only its header in the clear), the author's verified key and the scope key of its epoch (`UNREADABLE` when it
    cannot be opened, also once the task's key is gone)."""
    opened = taskseal.unwrap_event(sealed)  # the task's layer first (ADR-776 section 2a); None once its key is gone
    if opened is None:
        raise KeyError("task_key_gone")
    key = await load_scope_key(conn, storage_key, "wg", wg_id, opened["header"]["epoch"])
    return parse_json(open_event(cast(bytes, key), opened, b64u_decode(sig)))


async def params(
    conn: AsyncConnection[Any],
    storage_key: bytes,
    prompt: ChildPrompt,
    *,
    child_id: str,
    parent_id: str,
    first: str | None = None,
) -> dict[str, Any] | None:
    """The parameters of a listed instruction of a child placed here (module docstring), None while the event has not
    arrived or when it is not an instruction of the parent to this child. For the hub's next attempt of a refused child
    (`first`: the first child of its chain, `chains`) an instruction that names that first child is one to this child:
    the parent holds that ID (`subagents.retries`)."""
    cursor = await conn.execute(
        "SELECT operation_id::text, wg_id::text, session_id::text, author_sig, sealed FROM runner.child_params"
        " WHERE event_id = %s",
        (prompt.params_event_id,),
    )
    row = await cursor.fetchone()
    if row is None or row[0] != prompt.operation_id or row[2] != parent_id:
        return None
    try:
        body = await _open(conn, storage_key, row[1], row[4], row[3])
        kind, found = body["type"], dict(body["params"])
        fits = body["operation_id"] == prompt.operation_id and (
            (kind == INSTRUCT and found["session_id"] in (child_id, first) and isinstance(found["prompt"], str))
            or (kind == REQUEST and isinstance(found["purpose"], str) and isinstance(found["prompt"], str))
        )
    except UNREADABLE:
        return None
    return {**found, "type": kind} if fits else None


async def own_params(conn: AsyncConnection[Any], prompt: ChildPrompt, *, parent_id: str) -> dict[str, Any] | None:
    """`params` of an instruction of a parent on this very device: its own operation's, which never came through the
    inbox; None when the operation is not here or is none of that parent."""
    cursor = await conn.execute(
        "SELECT 1 FROM runner.operation WHERE id = %s AND session_id = %s AND type = ANY(%s)",
        (prompt.operation_id, parent_id, sorted(PARAM_TYPES)),
    )
    if await cursor.fetchone() is None:
        return None
    operation = await operation_records.get(conn, prompt.operation_id)
    assert operation is not None
    return {**operation.params, "type": operation.type}


async def _outputs(
    conn: AsyncConnection[Any], storage_key: bytes, child: RemoteChild
) -> AsyncGenerator[tuple[str, dict[str, Any]]]:
    """`(kind, body)` of the kept outputs of the child, newest first (an event that cannot be opened is skipped)."""
    cursor = await conn.execute(
        "SELECT kind, author_sig, sealed FROM runner.remote_child_event WHERE session_id = %s AND kind = %s"
        " ORDER BY scope_seq DESC",
        (child.session_id, "session.output"),
    )
    for kind, sig, sealed in await cursor.fetchall():
        with contextlib.suppress(*UNREADABLE):
            yield str(kind), dict(await _open(conn, storage_key, child.wg_id, sealed, sig))


async def final_text(
    conn: AsyncConnection[Any], storage_key: bytes, child: RemoteChild, newest: instructions.Instruction | None = None
) -> str:
    """The result of the child's instruction `newest`: `results.text_of` of its kept outputs - the message `tick` kept
    when it closed the turn (`result_message`), else the last message of that turn as far as it arrived
    (`turn_message`; `""` for a turn without one), so a turn a person typed into the child's pane afterwards is never
    the instruction's result (KONZEPT E-56, as `turns.Turns._text` for a local child) - or the text kept with the
    instruction (`results.kept`, which outlasts the kept outputs and the child, ADR-088 amendment PR-5819), whichever
    is the fuller one: records of that message that arrive after the turn was closed (`settle_max_s`) still count, and
    outputs that are gone take nothing away. Without an instruction, or without a mark naming it, the child's newest
    message."""
    message, kept = None, None
    if newest is not None:
        kept = await results.kept(conn, child.task_id, newest.operation_id)
        message = newest.result_message
        if message is None:
            if kept is not None:
                return kept
            marked, message = await turn_message(conn, storage_key, child, newest.operation_id)
            if marked and message is None:
                return ""
    text = await results.text_of(_outputs(conn, storage_key, child), message)
    return text if kept is None or len(text) > len(kept) else kept


async def keep_dropped(conn: AsyncConnection[Any], storage_key: bytes, before: datetime) -> None:
    """Keep the result of every `stopped` child that ended before `before` with its newest instruction, in the
    transaction that drops the child's kept events (`Remote.reconcile`): the answer of that moment (`final_text`), also
    of a turn the child was stopped in before `tick` closed it, and with every record that arrived later. A turn without
    a message keeps nothing."""
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        f"SELECT {COLUMNS} FROM runner.remote_child WHERE ended_at < %s AND state = 'stopped'"
        " AND EXISTS (SELECT 1 FROM runner.remote_child_event e WHERE e.session_id = remote_child.session_id)",
        (before,),
    )
    children = [RemoteChild(**row) for row in await cursor.fetchall()]
    newest = await instructions.newest_delivered(conn, [child.session_id for child in children])
    for child in children:
        found = newest.get(child.session_id)
        text = "" if found is None else await final_text(conn, storage_key, child, found)
        if found is not None and text:
            await results.keep(conn, child.task_id, found.operation_id, text, renew=True)


async def turn_message(
    conn: AsyncConnection[Any], storage_key: bytes, child: RemoteChild, instruction_id: str
) -> tuple[bool, str | None]:
    """`(marked, message)`: whether a mark names the instruction (`mark_accepted`), and the `message_id` of the last
    message of the turn it began, by the child's own order (`scope_seq`): its outputs above its newest mark (a second
    one follows an instruction not taken at first, `NO_ANSWER`) and below the next start
    mark - those before the end mark of the instruction (`mark_ended`, `turn_end_of`), then the records right
    after it that continue the transcript turn of the last of them (the outputs of a turn's last message may follow its
    end). The first output after the end of another transcript turn - a turn a person typed into the pane - ends it; a
    turn whose outputs all follow its end takes the transcript turn of the first of them. An output of a transcript turn
    at or above the `turn_ceiling` of the end mark - a prompt the child accepted during the instruction's turn, for
    example one a person typed while the platform waited to continue it (`model.retry`) - is none of the turn's
    (`instructions.ceiling`, as `results.final` for a local child). None without an output."""
    cursor = await conn.execute(
        "SELECT kind, scope_seq, turn_end, instruction_id::text, author_sig, sealed FROM runner.remote_child_event"
        " WHERE session_id = %s ORDER BY scope_seq",
        (child.session_id,),
    )
    rows = await cursor.fetchall()
    mark = max((row[1] for row in rows if row[3] == instruction_id and row[2] is None), default=None)
    if mark is None:
        return False, None
    after = [row for row in rows if row[1] > mark]
    bound = next((row[1] for row in after if row[0] == MARK and row[2] is None), None)
    end = next((row for row in after if row[2] is not None and row[3] == instruction_id), None)
    stop = None if end is None else end[1]
    ceiling = None if end is None else await _ceiling(conn, storage_key, child, end[5], end[4])
    before: list[tuple[str, int]] = []
    later: list[tuple[str, int]] = []
    for kind, seq, _end, _named, sig, sealed in after:
        if kind != "session.output" or (bound is not None and seq > bound):
            continue
        with contextlib.suppress(*UNREADABLE):
            body = await _open(conn, storage_key, child.wg_id, sealed, sig)
            entry = (str(body.get("message_id", "")), results.turn_of(body))
            if ceiling is not None and entry[1] >= ceiling:
                continue  # a prompt accepted during the instruction's turn began this one: none of its result
            (before if stop is None or seq < stop else later).append(entry)
    run = later if not before else [before[-1], *later]
    if not run:
        return True, None
    chosen = run[0]
    for entry in run[1:]:
        if entry[1] != run[0][1]:
            break  # another transcript turn after the instruction's: no part of its result
        chosen = entry
    return True, chosen[0]


async def _ceiling(
    conn: AsyncConnection[Any], storage_key: bytes, child: RemoteChild, sealed: Any, sig: str
) -> int | None:
    """The `turn_ceiling` an end mark names (`mark_ended`), None without one or when it cannot be opened."""
    with contextlib.suppress(*UNREADABLE):
        found = (await _open(conn, storage_key, child.wg_id, sealed, sig))["details"].get("turn_ceiling")
        return found if type(found) is int and found > 0 else None
    return None


async def turn_end_of(conn: AsyncConnection[Any], child_id: str, instruction_id: str) -> datetime | None:
    """When the end of the turn the child began with `instruction_id` arrived, None while it has not: the end mark
    naming the instruction (`mark_ended`) whose `scope_seq` lies above its newest start mark (`mark_accepted`). Only the
    child's device ends a turn: a `Stop` or `StopFailure` of the child ends nothing here, so a turn a retryable model
    error ended runs on while the platform continues it on the child's device (`model.retry`), as for a local child.
    The child's own event order decides, never the times its events arrived here."""
    cursor = await conn.execute(
        "SELECT e.received_at FROM runner.remote_child_event m JOIN runner.remote_child_event e"
        " ON e.session_id = m.session_id AND e.instruction_id = m.instruction_id AND e.turn_end IS NOT NULL"
        " AND e.scope_seq > m.scope_seq"
        " WHERE m.session_id = %s AND m.instruction_id = %s AND m.turn_end IS NULL AND NOT EXISTS"
        " (SELECT 1 FROM runner.remote_child_event n WHERE n.session_id = m.session_id"
        " AND n.instruction_id = m.instruction_id AND n.turn_end IS NULL AND n.scope_seq > m.scope_seq)"
        " ORDER BY e.scope_seq LIMIT 1",
        (child_id, instruction_id),
    )
    row = await cursor.fetchone()
    return None if row is None else cast(datetime, row[0])


_TURN_STORED = (
    "SELECT 1 FROM runner.subagent_instruction i JOIN runner.ping p ON p.session_id = %(parent)s AND (p.id = %(ping)s"
    " OR (p.kind = %(kind)s AND p.ref = %(child)s AND p.hub_id = p.id AND p.created_at >= i.ended_at))"
    " WHERE i.operation_id = %(instruction)s AND i.child_session_id = %(child)s AND i.ended_at IS NOT NULL LIMIT 1"
)
"""A ping that tells a turn this device closed is kept for the parent: the turn's own one, by its ID, or the one the hub
listed for that end before this device handled it, stored after the turn's end with the hub's ID as its own
(`pings.same_end.told`)."""


async def _turn_stored(conn: AsyncConnection[Any], child: RemoteChild, instruction_id: str, turn_ping: str) -> bool:
    """Whether a ping of the child's turn `instruction_id` is stored for its parent (`runner.ping`, `pings.send`):
    the parent has it or gets it with the next flush, whatever became of the call that stored it - it may have failed
    after the store, and a former daemon may have made it. The hub's listed ping of that end counts like the turn's
    own: `notify` made no second one for it then (`pings.same_end.told`), so no row has the turn's ID, and it would
    drop the end under that ID in the same way. Only a turn this device closed counts (`tick` closes a turn and then
    pings it): the end of a child whose turn was still open carries that turn's ID itself, so its own stored ping is
    no ping of the turn."""
    given = {
        "instruction": instruction_id,
        "child": child.session_id,
        "ping": turn_ping,
        "parent": child.parent_id,
        "kind": FinishedPing.kind,
    }
    return await (await conn.execute(_TURN_STORED, given)).fetchone() is not None


_KEEP_END = "UPDATE runner.remote_child SET end_ping = %s, end_release = %s WHERE session_id = %s AND end_ping IS NULL"
"""The ID the end of a remote child is told with and whether it is told as a release, kept before the ping is sent
(`Remote._ping`)."""
_KEEP_STOP = "UPDATE runner.remote_child SET stop_asked = true WHERE session_id = %s"
"""The parent's own `subagent.stop` of a remote child (`Remote.stop`)."""


async def _end_told(conn: AsyncConnection[Any], child_id: str) -> tuple[str | None, bool | None, bool]:
    """The ID the end of the remote child was told with before (None: not yet), whether it was told as a release
    (None: not yet, or kept by a runner that did not keep it), and whether its parent asked for its stop. All are kept
    in the child's row, since the choice of that ID must not change with a restart of the daemon: a repeated end is
    dropped only under the same ID, and a stop the parent asked for is never told as a release."""
    cursor = await conn.execute(
        "SELECT end_ping::text, end_release, stop_asked FROM runner.remote_child WHERE session_id = %s", (child_id,)
    )
    row = await cursor.fetchone()
    return (None, None, False) if row is None else (row[0], row[1], bool(row[2]))


async def _instructions_of(conn: AsyncConnection[Any], child_id: str) -> list[str]:
    """The IDs of every instruction this device recorded for the child, handed over or not: an end kept without its
    release flag is a release when its ID is the release ID of one of them (`Remote._ping`)."""
    cursor = await conn.execute(
        "SELECT operation_id::text FROM runner.subagent_instruction WHERE child_session_id = %s", (child_id,)
    )
    return [str(row[0]) for row in await cursor.fetchall()]


# -- the controller's part --------------------------------------------------------------------------------------------


class Remote:
    """The remote children of one daemon (module docstring); `controller` is `controller.Subagents`."""

    def __init__(self, controller: Any) -> None:
        from agent_runner.subagents.controller import (  # noqa: PLC0415 - the controller imports this module
            FRESH_S,
            SETTLE_MAX_S,
            SETTLE_S,
        )
        from agent_runner.subagents.turns import WAIT_S  # noqa: PLC0415 - the turns import this module

        self.c = controller
        self.env = controller.env
        self.settle_s = SETTLE_S
        """The end of a remote child's turn settles no earlier than this after this device first saw it (`_settled`):
        the outputs of the turn's last message may follow its end mark (the controller's `SETTLE_S`, the same job for a
        local child's transcript records that follow the end)."""
        self.settle_max_s = SETTLE_MAX_S
        """The outer bound of that settling (the controller's `SETTLE_MAX_S`): a workgroup scope that never drains
        (blocked, or the hub keeps answering `more`) or a device without an inbox never holds a turn open for good."""
        self.ends: dict[str, tuple[float, int | None]] = {}
        """Per turn end seen and not settled yet (`child:instruction`): when this device first saw it, and the inbox's
        pull count once `settle_s` had passed (a later pull that drains the workgroup's scope settles it); the end of a
        child as `child:end`."""
        self.closing: dict[str, tuple[RemoteChild, str | None]] = {}
        """The children whose end `reconcile` recorded and whose end ping waits for the end to settle (`tick`), with
        the ID of their newest instruction; it lives in memory only, so the first `tick` of a daemon fills it again from
        the store (`_restore`)."""
        self.released: set[str] = set()
        """The children that began to end while they were `suspended` and that no `subagent.stop` of their parent ended:
        their device ended them for a VM move (`turns.Turns.release`, ADR-093 addendum PR-4761), or something else did
        that the hub's list does not tell apart and the parent does not know of either. Their end is pinged
        with an ID of its own (`turns.released_ping_id`) and wakes nobody, as for a local child. A child whose
        `suspended` state no snapshot of the hub's list showed - `idle`, then `stopping` or `stopped` - is not in this
        set; its end is told the same way once the ping of its last turn is stored for the parent or told otherwise
        (`_ping`, `told`, `_turn_stored`), since the turn's ID, repeated, would be dropped. The set is in memory only:
        after a restart in between, the end of a child seen `suspended` before it is told by the stored ping of its
        last turn alone, and `view` answers `stopped` all the same."""
        self.asked: set[str] = set()
        """The children a `subagent.stop` of their parent ends (`stop`); kept in the child's row as well
        (`remote_child.stop_asked`), for the daemon that tells the end after a restart."""
        self.restored = False
        """Whether `tick` took up the end pings of the children that ended before this daemon started (`_restore`)."""
        self.done: set[str] = set()
        """The children whose end settled (`_end_settled`)."""
        self.fresh_s = FRESH_S
        """A child the hub does not list (yet) is not taken for ended within this time of its record, and a `jobs`
        report the hub does not list is sent again after it: a desired state may predate them (the controller's
        `FRESH_S`, the same job for local children)."""
        self.wait_s = WAIT_S
        """The pause of an executor that waits for the hub's listing (`turns.WAIT_S`, the pause of an instruction
        that waits for its turn)."""
        self.placing: dict[str, asyncio.Task[None]] = {}
        """The starts and hand-overs of children placed here under way, one per child."""
        self.pinged: set[str] = set()
        self.told: set[str] = set()
        """The keys of `pinged` whose `notify` returned (`_ping`): the ping is stored, or the hub's own ping told that
        end (`pings.same_end`). What a failed `notify` or a former daemon stored is read from the store
        (`_turn_stored`)."""
        self.waiting: dict[str, float] = {}
        """When the clock of a placed child whose request this device could not take yet started (`PARAMS_WAIT_S`)."""
        self.first_pull: dict[str, int] = {}
        """The inbox's pull count when this device first saw such a child: its clock starts once a later pull drained
        the workgroup's scope (`inbox.pull.Inbox.drained`)."""
        self.sighted: dict[str, float] = {}
        """When this device first saw such a child (the start of `PARAMS_CEILING_S`)."""
        self.jobs: dict[str, tuple[bool, float]] = {}
        """The `jobs` last reported per child placed here and when (`report_jobs`)."""
        self.answered: dict[str, int] = {}
        """Per listed instruction this device answered: a position of the outbox at or above its answer (`_answer`). In
        memory only: a daemon that starts answers an instruction that is still listed once more."""

    def line(self, text: str) -> None:
        self.c.line(f"remote {text}")

    async def _require_move(self) -> None:
        """An instruction or stop of a parent here to its child elsewhere needs a hub that takes `child_prompt`. A
        daemon that just started has no device state yet and cannot tell: it waits for the first one (PR 3021)."""
        while self.env.desired is None:
            await self.c.sleep(self.wait_s)
        if not moving(self.env.desired):
            raise OperationFailed("upstream_error", message=NO_MOVE)

    async def _route(self, operation_id: str, child_id: str, step: str, *, code: str | None = None) -> bool:
        """The item `child_prompt`, only to a hub that sends `capacity_move` (`moving`); a hub that stopped sending
        it gets none (a start or hand-over under way when it stopped). Whether it was written."""
        if not moving(self.env.desired):
            self.line(f"not_routed child_session_id={child_id} operation_id={operation_id} step={step}")
            return False
        body = {"operation_id": operation_id, "session_id": child_id, "step": step, "at": self.env.at()}
        if code is not None:
            body["code"] = code
        async with self.env.transaction() as conn:
            await self.env.outbox.enqueue(conn, ITEM, body)
        return True

    async def _answer(self, operation_id: str, child_id: str, step: str, *, code: str | None = None) -> None:
        """Step `accepted` or `refused` of a listed instruction, with the position the outbox has after it."""
        if await self._route(operation_id, child_id, step, code=code):
            async with store_session(self.env.db) as conn, conn.transaction():
                self.answered[operation_id] = await outbox.head(conn)

    async def _under_way(self, operation_id: str) -> bool:
        """Whether this device answered the instruction and the hub has not acknowledged the answer yet."""
        position = self.answered.get(operation_id)
        if position is None:
            return False
        async with store_session(self.env.db) as conn:
            pushed = await outbox.pushed_origin_seq(conn)
        return pushed is None or pushed < position

    # -- the parent's device --------------------------------------------------------------------------------------

    async def start(self, ctx: OperationContext, child: RemoteChild) -> dict[str, Any]:
        """`subagent.request` of a child the hub placed elsewhere: its first instruction; the result once the hub lists
        the child started (any state but `requested`), as a local start answers once the start ran. A child whose
        device failed it (`failed`, e.g. `agent_start_failed` after `PARAMS_WAIT_S`) or that ended fails the request -
        unless a device refused it for capacity and the hub lists its next attempt (`retries`): the request then follows
        the attempt and answers the first child's ID. While it waits, the request's `pending` answer says why
        (`_say_waiting`)."""
        await self.c.turns.record_request(ctx.operation, child.session_id, child.parent_id)
        self.line(f"placed child_session_id={child.session_id} parent_session_id={child.parent_id}")
        try:
            return await self._started(ctx.operation.id, child)
        finally:
            self._say_waiting(ctx.operation.id, None)

    def _say_waiting(self, operation_id: str, said: str | None) -> None:
        """Hand the sentence why the start of a request waits to the pipeline (`Pipeline.start_wait`), None once it
        waits no more; without a pipeline nobody is told."""
        from agent_runner.operations import pipeline  # noqa: PLC0415 - the pipeline imports the extension points

        found = pipeline.existing(self.env.context)
        if found is not None:
            found.start_wait(operation_id, said, self.wait_s)

    async def _started(self, operation_id: str, child: RemoteChild) -> dict[str, Any]:
        """The wait of `start`."""
        asked = child.session_id
        while True:
            here = await self._here(child.session_id)
            if here is not None:
                # the hub placed it beside its parent (ADR-2928): answered like a child this device started itself,
                # once its start ran; what became of it is the session's
                if here.state != "requested":
                    return {"session_id": asked}
                await self.c.sleep(self.wait_s)
                continue
            entry = listing(self.env.desired).get(child.session_id)
            state = None if entry is None else entry.get("state")
            if state is None or state == "requested":
                state = (await self._current(child.session_id)).state  # an end the reconcile recorded
            if state == "failed":
                async with store_session(self.env.db) as conn:
                    newest = await retries.current(conn, asked)
                if newest != child.session_id:
                    # a device refused it for capacity and the hub tries it again elsewhere: the request follows the
                    # attempt and answers the ID the parent holds (`retries`)
                    self.line(f"start_retried child_session_id={asked} attempt={newest}")
                    child = await self._current(newest)
                    continue
                if any(item.get("retry_of") == asked for item in listing(self.env.desired).values()):
                    await self.c.sleep(self.wait_s)  # listed, not recorded yet: the next reconcile records it
                    continue
            if state in FINAL or state == "stopping":
                # a child no access serves the model of the owner's setting for subagents for: the sentence that
                # names the setting, as the hub lists it (ADR-1032 section 3); every other failed start as before
                unserved = orders.listed_setting_failure(entry) if state == "failed" else None
                kind = "start_failed" if unserved is None else "setting_model_unserved"
                self.line(f"{kind} child_session_id={child.session_id} state={state}")
                raise OperationFailed("upstream_error", message=unserved or START_FAILED)
            if state != "requested":
                return {"session_id": asked}
            code = retries.listed_reason(entry or {}, child.session_id, self.line)
            self._say_waiting(
                operation_id, retries.CAUSE_STARTING if code is None else retries.cause_of(code, None, waiting=True)
            )
            await self.c.sleep(self.wait_s)

    def _own(self, child: RemoteChild, parent: Any) -> None:
        if child.parent_id != parent.id or child.task_id != parent.task_id or child.state in ENDING:
            raise OperationFailed("not_found", message=NOT_CHILD)

    async def _here(self, child_id: str) -> LocalSession | None:
        """The session row of a child the hub placed beside its parent meanwhile, None for one elsewhere."""
        async with store_session(self.env.db) as conn:
            return await records.get(conn, child_id)

    async def _current(self, child_id: str) -> RemoteChild:
        async with store_session(self.env.db) as conn:
            found = await recorded(conn, child_id)
        assert found is not None
        return found

    async def instruct(self, ctx: OperationContext, child: RemoteChild, prompt: str) -> dict[str, Any]:
        """`subagent.instruct` of a remote child (module docstring); `prompt` travels in the operation's params. One
        recorded before a restart of the daemon (`resumed`) passed the check of its child then: the hub's listing
        answers it, also for a child that ended since, and the hub keeps a repeated step `routed` once (PR 3021)."""
        op = ctx.operation
        recorded = None
        if ctx.resumed:
            async with store_session(self.env.db) as conn:
                recorded = await instructions.get(conn, op.id)
        if recorded is not None and recorded.delivered_at is not None:
            return {"session_id": child.session_id, "instruction_id": op.id}
        if recorded is None:
            self._own(child, ctx.session)
        await self._require_move()
        async with self.env.transaction() as conn:
            await instructions.add(
                conn,
                operation_id=op.id,
                child_id=child.session_id,
                parent_id=child.parent_id,
                # a typed turn's writer is never passed on to a child (`turns.passed_on`, ADR-636 point 5)
                actor_id=None if getattr(op, "actor_typed", False) else op.actor_id,
                created_at=op.created_at,
            )
        await self._route(op.id, child.session_id, ROUTED)
        self.line(f"routed child_session_id={child.session_id} operation_id={op.id} chars={len(prompt)}")
        while True:
            if await self._here(child.session_id) is not None:
                # placed beside its parent meanwhile: handed over here like to every local child
                handed: dict[str, Any] = await self.c.turns.hand_over_waiting(
                    op, child.parent_id, child.session_id, prompt
                )
                return handed
            listed = listing(self.env.desired).get(child.session_id)
            refused = {item["operation_id"]: item["code"] for item in (listed or {}).get("refused", [])}
            if op.id in refused:
                # the child's device can never hand it over (a terminal answer): the operation fails with its code
                raise OperationFailed(str(refused[op.id]), message=REFUSED)
            if listed is not None and op.id in listed.get("accepted", []):
                async with self.env.transaction() as conn:
                    await instructions.delivered(conn, op.id, datetime.fromtimestamp(self.env.wall(), UTC))
                return {"session_id": child.session_id, "instruction_id": op.id}
            if (await self._current(child.session_id)).state in ENDING:
                raise OperationFailed("not_found", message=ENDED)
            await self.c.sleep(self.wait_s)

    async def stop(self, ctx: OperationContext, child: RemoteChild) -> dict[str, Any]:
        """`subagent.stop` of a remote child (module docstring)."""
        if child.state in FINAL and child.parent_id == ctx.session.id:
            return {"session_id": child.session_id, "state": child.state}
        if child.parent_id != ctx.session.id or child.task_id != ctx.session.task_id:
            raise OperationFailed("not_found", message=NOT_CHILD)
        await self._require_move()
        self.asked.add(child.session_id)
        async with self.env.transaction() as conn:
            await conn.execute(_KEEP_STOP, (child.session_id,))
        await self._route(ctx.operation.id, child.session_id, ROUTED)
        while (found := await self._current(child.session_id)).state not in ENDING:
            if await self._here(child.session_id) is not None:
                stopped: dict[str, Any] = await self.c.turns.stop_here(ctx, child.session_id)
                return stopped
            await self.c.sleep(self.wait_s)
        return {"session_id": child.session_id, "state": found.state if found.state in FINAL else "stopping"}

    async def reconcile(self, desired: Mapping[str, Any] | None) -> None:
        """The states of the remote children from `remote_children`, then the pruning: the kept events of remote
        children that ended longer ago than `MAX_ENDED_AGE` (their rows stay), their ping keys and ends, and - only
        against a device state the hub sent - kept `operation.params` events older than `KEEP_PARAMS` that no child
        placed here lists, and the clocks of children and instructions no longer listed (`_late`)."""
        listed = listing(desired)
        here = placed(desired)
        beside = listed_here(desired)
        kept = [prompt.params_event_id for prompts in here.values() for prompt in prompts]
        now = datetime.fromtimestamp(self.env.wall(), UTC)
        ended: list[RemoteChild] = []
        async with self.env.transaction() as conn:
            # the hub's next attempts of children a device refused for capacity (`retries`, SUBAGENT-RETRY)
            for attempt in await retries.record(conn, listed, self.env.wall()):
                self.line(f"attempt_recorded child_session_id={attempt}")
            await retries.keep(conn, desired)  # the hub's decisions about refused children, kept once first seen
            for child in await live(conn):
                entry = listed.get(child.session_id)
                if entry is None and (
                    child.session_id in beside or (now - child.created_at).total_seconds() < self.fresh_s
                ):
                    continue  # not listed yet, or placed beside its parent: this device starts it now
                state = "stopped" if entry is None else str(entry.get("state", child.state))
                await conn.execute(
                    "UPDATE runner.remote_child SET state = %s, ended_at = CASE WHEN %s THEN %s ELSE ended_at END"
                    " WHERE session_id = %s",
                    (state, state in FINAL, now, child.session_id),
                )
                if child.state == "suspended" and state in ("stopping", "stopped") and entry is not None:
                    self.released.add(child.session_id)
                if state in FINAL:
                    ended.append(replace(child, state=state, ended_at=now))
            await keep_dropped(conn, self.env.storage_key, now - MAX_ENDED_AGE)
            await conn.execute(
                "DELETE FROM runner.remote_child_event e USING runner.remote_child c"
                " WHERE e.session_id = c.session_id AND c.ended_at < %s",
                (now - MAX_ENDED_AGE,),
            )
            cursor = await conn.execute(
                "SELECT session_id::text FROM runner.remote_child WHERE ended_at IS NULL OR ended_at >= %s",
                (now - MAX_ENDED_AGE,),
            )
            recent = {str(row[0]) for row in await cursor.fetchall()}
            if desired is not None:
                await conn.execute(
                    "DELETE FROM runner.child_params WHERE kept_at < now() - make_interval(secs => %s)"
                    " AND NOT (event_id::text = ANY(%s::text[]))",
                    (KEEP_PARAMS.total_seconds(), kept),
                )
            newest = await instructions.newest_delivered(conn, [child.session_id for child in ended])
        self.pinged = {key for key in self.pinged if key.split(":", 1)[0] in recent}
        self.told = {key for key in self.told if key.split(":", 1)[0] in recent}
        self.ends = {key: value for key, value in self.ends.items() if key.split(":", 1)[0] in recent}
        self.done &= recent
        self.released &= recent
        self.asked &= recent
        if desired is not None:
            current = set(here) | {prompt.operation_id for prompts in here.values() for prompt in prompts}
            for clocks in (self.waiting, self.first_pull, self.sighted):
                for key in [key for key in clocks if key not in current]:
                    del clocks[key]
            self.answered = {key: position for key, position in self.answered.items() if key in current}
        for child in ended:
            # the end pings once it settled, with the ID of its newest instruction, as a local child's end
            # (`controller._ended`)
            found = newest.get(child.session_id)
            self.closing[child.session_id] = (child, None if found is None else found.operation_id)
        self.c.wake()

    async def tick(self) -> None:
        """On the child's device the jobs of the children placed here (`report_jobs`); on the parent's device every
        handed-over instruction of a remote child whose turn is still open and has its end mark above its start mark
        (`turn_end_of`) that settled (`_settled`), oldest first: that instruction's turn ended and the parent is
        pinged once per daemon and instruction (module docstring). Not only the newest: the child's device may have
        accepted a later instruction before this device saw the end of an earlier turn - the hub's listing and the inbox
        are two channels - and each turn is closed and pinged on its own, as `turns.Turns.ping_earlier` does for a local
        child. Then the end ping of every child whose recorded end settled (`closing`, `_end_settled`); the first tick
        of a daemon takes up the end pings of children that ended before it started and pings again the turns of live
        children that ended before it started (`_restore`)."""
        await self.report_jobs()
        async with store_session(self.env.db) as conn:
            restored = [] if self.restored else await self._restore(conn)
            running = {child.session_id: child for child in await live(conn)}
            pending = await instructions.open_delivered(conn, list(running))
        for child, turn_id in restored:
            await self._ping(child, f"{child.session_id}:{turn_id}", turn_id)
        for found in pending:
            child = running[found.child_session_id]
            key = f"{child.session_id}:{found.operation_id}"
            assert found.delivered_at is not None
            async with self.env.transaction() as conn:
                ended = await turn_end_of(conn, child.session_id, found.operation_id)
                if ended is None:
                    # also after a newer start mark: the end seen before is none, and the real one settles by itself
                    self.ends.pop(key, None)
                    continue
                if not self._settled(key, child.wg_id):
                    continue
                await instructions.accepted(conn, child.session_id, found.operation_id, found.delivered_at)
                await instructions.turn_ended(conn, child.session_id, ended)
                # the turn's own last message is the instruction's result, kept now (a later typed turn is none)
                _marked, message = await turn_message(conn, self.env.storage_key, child, found.operation_id)
                await instructions.result_message(conn, found.operation_id, message)
                if message is not None:
                    # and its text, which the kept outputs hold only until an hour after the child's end
                    text = await results.text_of(_outputs(conn, self.env.storage_key, child), message)
                    await results.keep(conn, child.task_id, found.operation_id, text)
            self.ends.pop(key, None)
            self.line(f"turn_ended child_session_id={child.session_id} instruction_id={found.operation_id}")
            await self._ping(child, key, found.operation_id)
        for child_id, (ended_child, instruction_id) in list(self.closing.items()):
            if not self._end_settled(ended_child):
                continue
            self.line(f"end_settled child_session_id={child_id} state={ended_child.state}")
            try:
                await self._ping(ended_child, f"{child_id}:end", instruction_id)
            except Exception as exc:
                # the store did not answer, so nothing was told and the end is not marked as pinged: it stays in
                # `closing`, and the next tick tells it; the ends of the other children go on
                self.line(f"end_ping_failed child_session_id={child_id} error={type(exc).__name__}")
                continue
            self.closing.pop(child_id, None)

    async def _restore(self, conn: AsyncConnection[Any]) -> list[tuple[RemoteChild, str]]:
        """The end pings that a former daemon may not have sent: `reconcile` recorded the end in the store, but
        `closing` lives in memory only. Every remote child that ended within `store.RECENT_S` and that this daemon has
        neither put into `closing` nor pinged goes into `closing` with the ID of its newest handed-over instruction, so
        `tick` pings it once its end settled (`_end_settled`: an end older than `settle_max_s` at once, a younger one
        like an end seen now), as `controller.Subagents.tick` pings a local child that ended before a restart again
        with its stable ping ID; the guest drops a repeat.

        The turn pings likewise: `tick` closes a turn in the store and only then pings it, so a daemon that stopped
        between the two never sent that ping. Answered are the instructions of every live remote child whose turn ended
        within `store.RECENT_S`, oldest end first, which `tick` pings again with their stable ping IDs
        (`turns.ping_id`). (An ended child's last turn shares its ping ID with the child's end ping above.)"""
        since = datetime.fromtimestamp(self.env.wall() - store.RECENT_S, UTC)
        cursor = conn.cursor(row_factory=dict_row)
        await cursor.execute(
            f"SELECT {COLUMNS} FROM runner.remote_child WHERE ended_at >= %s ORDER BY ended_at, session_id", (since,)
        )
        ended = [
            child
            for child in (RemoteChild(**row) for row in await cursor.fetchall())
            if child.session_id not in self.closing and f"{child.session_id}:end" not in self.pinged
        ]
        newest = await instructions.newest_delivered(conn, [child.session_id for child in ended])
        for child in ended:
            found = newest.get(child.session_id)
            self.closing[child.session_id] = (child, None if found is None else found.operation_id)
            self.line(f"end_restored child_session_id={child.session_id} state={child.state}")
        running = {child.session_id: child for child in await live(conn)}
        turns = [
            (running[found.child_session_id], found.operation_id)
            for found in await instructions.ended_since(conn, list(running), since)
        ]
        for child, instruction_id in turns:
            self.line(f"turn_restored child_session_id={child.session_id} instruction_id={instruction_id}")
        self.restored = True
        return turns

    def _end_settled(self, child: RemoteChild) -> bool:
        """Whether the recorded end of `child` settled, so the outputs of its last turn that follow the hub's listing
        of its end arrived: as a turn's end (`_settled`, from this device's first sight of the end), or once its end is
        `settle_max_s` old on the wall clock (an end recorded before a restart of this daemon). A `failed` child has no
        final text: its end needs no settling, as for a local child (`controller.Subagents.settled`)."""
        if child.state == "failed" or child.session_id in self.done:
            return True
        key = f"{child.session_id}:end"
        old = self.env.wall() - cast(datetime, child.ended_at).timestamp() >= self.settle_max_s
        if not old and not self._settled(key, child.wg_id):
            return False
        self.ends.pop(key, None)
        self.done.add(child.session_id)
        return True

    def _settled(self, key: str, wg_id: str) -> bool:
        """Whether the end `key` (a turn's seen by `tick`, or a child's, `_end_settled`) settled, so the outputs of the
        last message that follow it arrived: `settle_s` after this device first saw the end, and a pull begun after that
        moment drained the workgroup's scope (`inbox.pull.Inbox.drained`: it holds every event the hub had then); at
        the latest `settle_max_s` after the first sight."""
        from agent_runner.inbox.pull import inbox_for  # noqa: PLC0415 - the inbox discovers this area's consumer

        now = self.env.clock()
        seen, mark = self.ends.setdefault(key, (now, None))
        if now - seen >= self.settle_max_s:
            return True
        inbox = inbox_for(self.env.context)
        if now - seen < self.settle_s or inbox is None:
            return False  # too early, or no inbox that could drain: the outer bound decides
        if mark is None:
            mark = inbox.started
            self.ends[key] = (seen, mark)
            # the pull that settles it begins now: the hub hints only kinds a device consumes (ADR-1191), so no hint
            # of another kind may be what starts it
            inbox.request()
        return inbox.drained.get(wg_id, 0) > mark

    async def _ping(self, child: RemoteChild, key: str, instruction_id: str | None) -> None:
        """`subagent.finished` to a parent that has not ended, once per daemon and `key` (a turn, or the end), with the
        stable ping ID of `instruction_id` (`turns.ping_id`; None: the ID per child, `controller.ping_id`), as for a
        local child. The end of a child its device ended for a VM move has an ID of its own and never wakes the
        suspended parent (`released`). The ID an end is first told with is kept in the child's row before the ping goes
        out, with whether it is a release (`remote_child.end_ping`, `end_release`), and every later ping of that end
        sends both as kept, also by a later daemon (`_restore`): so a repeat is dropped as one, and an end told under
        its last turn's ID is not told again as a release once that ping is stored. A store that fails before that ID
        is kept raises, with the key not marked as pinged: `tick` leaves the end in `closing` and tries it again."""
        from agent_runner.subagents.controller import ping_id as child_ping_id  # noqa: PLC0415 - imports this module
        from agent_runner.subagents.turns import ping_id, released_ping_id  # noqa: PLC0415 - turns uses this module

        if self.c.notify is None or key in self.pinged:
            return
        found = child_ping_id(child.session_id) if instruction_id is None else ping_id(child.session_id, instruction_id)
        own = released_ping_id(child.session_id, instruction_id or child.session_id)
        end = key == f"{child.session_id}:end"
        told, chosen, release, asked = False, None, None, child.session_id in self.asked
        async with store_session(self.env.db) as conn:
            parent = await records.get(conn, child.parent_id)
            if end:
                chosen, release, stopped = await _end_told(conn, child.session_id)
                asked = asked or stopped
                if chosen is not None and release is None:
                    # kept by a runner that did not keep the release with it: the ID of a release is made of the child
                    # or of one of its instructions, not only of the newest one handed over now
                    made_of = [child.session_id, *await _instructions_of(conn, child.session_id)]
                    release = chosen in {released_ping_id(child.session_id, one) for one in made_of}
            # the hub's list is read in snapshots: one may show the child `idle` and the next one `stopped`,
            # `suspended` never seen. Its last turn's ping was sent then (`told`), so the end with that turn's ID would
            # be dropped as a repeat and the parent would never learn of the end: it is a release as well. A turn's
            # ping that failed before it was stored told nothing: the end keeps that turn's ID then and wakes the
            # parent, as the first ping with it
            if end and chosen is None and instruction_id is not None:
                turn = f"{child.session_id}:{instruction_id}"
                told = turn in self.told or await _turn_stored(conn, child, instruction_id, found)
        if parent is None or parent.state in FINAL:
            return
        if chosen is not None:
            # the end was told before, by this daemon or a former one: the kept ID itself again, as a release or not
            # as it was kept, whatever the memory, the stored pings and the instructions say now - the end's own ping
            # may be the one stored under its last turn's ID, and an instruction marked as handed over since would
            # give another ID. An end kept before the release was kept with it is one when it has the ID of a release
            found, moved = chosen, bool(release)
        else:
            moved = end and child.state == "stopped" and not asked and (child.session_id in self.released or told)
            if moved:
                found = own
        if end and chosen is None:
            async with self.env.transaction() as conn:
                await conn.execute(_KEEP_END, (found, moved, child.session_id))
        # only now: a write above that failed leaves the key unpinged, and `tick` keeps the end pending for it
        self.pinged.add(key)
        try:
            ping = FinishedPing(child.parent_id, child.session_id, found, wake=not moved)
            await self.c.notify(self.env.context, ping)
            self.told.add(key)
        except Exception as exc:
            self.line(f"notify_failed child_session_id={child.session_id} error={type(exc).__name__}")

    async def view(self, caller: Any, child: RemoteChild) -> dict[str, Any] | None:
        """`get_subagent_result` for a remote child of `caller` (module docstring), None for anyone else's."""
        if child.parent_id != caller.id or child.task_id != caller.task_id:
            return None
        entry = listing(self.env.desired).get(child.session_id) or {}
        code = retries.listed_reason(entry, child.session_id, self.line)
        async with store_session(reader(self.env.db)) as conn:
            newest = (await instructions.newest(conn, [child.session_id])).get(child.session_id)
            if child.state in ENDING:
                ended = await self._ended_view(conn, child, newest)
                if ended["state"] == "stopping":
                    return await retries.ends_elsewhere(conn, caller, ended, entry)
                # why it failed, as the hub lists it (SUBAGENT-RETRY), for a guest that knows the fields
                return await retries.explained(conn, caller, ended, code if ended["state"] == "failed" else None)
            if newest is None or newest.ended_at is None:
                state = child.state if child.state in START_CHAIN else "working"
                answer: dict[str, Any] = {"session_id": child.session_id, "state": state}
                if newest is not None:
                    answer["instruction_id"] = newest.operation_id
                if child.state in retries.RESTING and not await self._end_seen(conn, child, newest):
                    # it rests while its instruction is open: what it waits for, as the hub lists it (ADR-4686)
                    return await retries.rests_elsewhere(conn, caller, answer, child.state, entry)
                # an attempt that waits for a device after a refusal for capacity says so (SUBAGENT-RETRY)
                waiting = code if state == "requested" else None
                return await retries.explained(conn, caller, answer, waiting, waiting=True)
            return {
                "session_id": child.session_id,
                "state": "suspended" if child.state in SUSPENDED else "idle",
                "final_text": await final_text(conn, self.env.storage_key, child, newest),
                "finished_at": time_text(newest.ended_at.timestamp()),
                "instruction_id": newest.operation_id,
            }

    async def _end_seen(
        self, conn: AsyncConnection[Any], child: RemoteChild, newest: instructions.Instruction | None
    ) -> bool:
        """Whether the end mark of the newest instruction's turn arrived: the turn is over and only its last outputs
        may still come (`_settled`), so `view` answers it as running until then."""
        return newest is not None and await turn_end_of(conn, child.session_id, newest.operation_id) is not None

    async def _ended_view(
        self, conn: AsyncConnection[Any], child: RemoteChild, newest: instructions.Instruction | None
    ) -> dict[str, Any]:
        """`view` of a child that ends or ended: `stopping` until its end settled (`_end_settled`: its last outputs
        may still come), then `failed`, or `stopped` with the last message of its last turn, as for a local child
        (`turns.Turns._ended_view`)."""
        if child.state == "stopping" or not self._end_settled(child):
            return {"session_id": child.session_id, "state": "stopping"}
        finished = time_text(cast(datetime, child.ended_at).timestamp())
        if child.state == "failed":
            return {"session_id": child.session_id, "state": "failed", "finished_at": finished}
        found = {
            "session_id": child.session_id,
            "state": "stopped",
            "final_text": await final_text(conn, self.env.storage_key, child, newest),
            "finished_at": finished,
        }
        return found if newest is None else {**found, "instruction_id": newest.operation_id}

    # -- the child's device ---------------------------------------------------------------------------------------

    def place(self, item: Desired, prompts: list[ChildPrompt], *, known: bool) -> None:
        """Start a listed child (`known` False) or hand its further instructions over, one task per child at a time;
        nothing while the hub sends no `capacity_move` (`moving`)."""
        running = self.placing.get(item.session_id)
        if (running is not None and not running.done()) or not moving(self.env.desired):
            return
        work = self._start(item, prompts) if not known else self._deliver(item, prompts)
        self.placing[item.session_id] = asyncio.ensure_future(work)

    async def _start(self, item: Desired, prompts: list[ChildPrompt]) -> None:
        from agent_runner.subagents.controller import ChildSpec  # noqa: PLC0415 - the controller uses this module

        parent_id = cast(str, item.parent_session_id)
        first = prompts[0] if prompts else None
        found = None if first is None else await self._params(item, first, parent_id=parent_id)
        if first is None or found is None or found["type"] != REQUEST:
            await self._overdue(item)
            return
        self._forget(item.session_id)
        # the hub lists the parent's binding for a child without a model of its own (ADR-791 section 2)
        desired = decided_model(self.env.desired, item, found.get("model_id"))
        named = bool(found.get("model_id"))
        starts_on = desired.model_id_pref if named else None
        self.c.specs[item.session_id] = ChildSpec(
            operation_id=first.operation_id,
            parent_id=parent_id,
            task_id=item.task_id,
            purpose=str(found["purpose"]),
            prompt=str(found["prompt"]),
            actor_id=first.triggered_by,
        )
        at = datetime.fromtimestamp(self.env.wall(), UTC)
        chain = chains(self.env.desired).get(item.session_id)
        async with store_session(self.env.db) as conn:
            if chain is not None:
                # nothing for a parent elsewhere: its operation is not here
                await retries.adopt(
                    conn,
                    item.session_id,
                    first=chain,
                    operation=first.operation_id,
                    parent_id=parent_id,
                    wall=self.env.wall(),
                )
            await instructions.add(
                conn,
                operation_id=first.operation_id,
                child_id=item.session_id,
                parent_id=parent_id,
                actor_id=first.triggered_by,
                created_at=at,
                delivered_at=at,
                requested_model=starts_on,  # no operation row of the request here: a resume and the week read it
            )
            if named:
                await instructions.starts_on(conn, first.operation_id, starts_on)  # recorded before its placement
        try:
            if ending(self.env.context):  # decided while the request was read: the next daemon starts it
                self.line(f"start_left child_session_id={item.session_id} reason=daemon_ends")
                return
            # a start already scheduled is the same start; an ended one has left no task
            with contextlib.suppress(Exception):
                self.c.service.schedule_start(desired)
                await asyncio.shield(self.c.service.tasks[item.session_id])
        finally:
            await self.c.forget_started(item.session_id)
        async with store_session(self.env.db) as conn:
            started = await records.get(conn, item.session_id)
        if started is None:
            return  # nothing recorded: the next reconcile starts it again
        await self._answer(first.operation_id, item.session_id, ACCEPTED)
        self.line(f"started child_session_id={item.session_id} parent_session_id={item.parent_session_id}")
        self.c.wake()

    async def report_jobs(self) -> None:
        """ADR-631 section 5: for each child placed here for a parent on another device, whether a job runs in one of
        its work VMs or in one of a session below it on this device (`workvm.manager.WorkVms.job_sessions`,
        `store.below`: the hub gets no report of a child whose parent runs here), sent to the hub as `jobs` of a
        `session_transition` of its current state while it differs from what the hub lists (`jobs` of the child in
        `sessions`); the hub counts such a child as keeping its parent's task, also while it is idle, and keeps every
        resting session above it (`jobs_below`). The state is read and the item enqueued in one
        transaction that holds the child's row under the order lock, as every transition of the session service does,
        so the restated state is never older than a transition before it. A report the hub does not list within
        `fresh_s` (a refused item, a lost one, a desired state that predates it) is sent again. A restart loses the
        daemon's jobs, so after one the work VMs are asked for those still running (`_runs`), and until they answered
        nothing is reported: what the hub lists stays. An ended or ending child reports nothing (the hub counts no ended
        child), nor does one whose end the hub ordered and a job keeps (`ends_keeping_jobs`: the hub holds it
        `stopping` and refuses a transition to the state it rests in), and nothing goes to a hub that sends no
        `capacity_move` (`moving`: the runner sends `jobs` only on that sign)."""
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415 - the work VM area is optional here

        if not moving(self.env.desired):
            return
        vms = workvm_service.existing(self.env.context)
        listed = with_jobs(self.env.desired)
        if vms is not None and vms.older:
            await vms.older_vms()  # those gone leave it also while no child asks: none is placed, or each has a job
        now = self.env.clock()
        for child_id in sorted(listed_here(self.env.desired, apart=True) - ends_keeping_jobs(self.env.desired)):
            jobs = False if vms is None else await self._runs(vms, child_id)
            sent = self.jobs.get(child_id)
            if jobs is None:
                continue
            if jobs == (child_id in listed) or (sent is not None and sent[0] == jobs and now - sent[1] < self.fresh_s):
                continue
            async with self.env.transaction() as conn:
                await order_lock(conn)
                child = await records.get(conn, child_id, lock=True)
                if child is None or child.state in ENDING:
                    continue
                body = {"session_id": child_id, "state": child.state, "reason": None, "at": self.env.at(), "jobs": jobs}
                await self.env.outbox.enqueue(conn, "session_transition", body)
            self.jobs[child_id] = (jobs, now)
            self.line(f"jobs child_session_id={child_id} running={int(jobs)}")

    async def _runs(self, vms: WorkVms, child_id: str) -> bool | None:
        """A job runs for the child or for a session below it on this device: one of this daemon
        (`WorkVms.job_sessions`), or one from before it in a work VM of theirs (`WorkVms.older_job`). None: such a VM
        has not answered yet. The sessions are read only while there is a job of this daemon or a VM from before it."""
        running = vms.job_sessions()
        if child_id in running:
            return True
        older = await vms.older_vms()
        if not running and not older:
            return False
        async with store_session(self.env.db) as conn:
            child = await records.get(conn, child_id)
            own = {child_id, *(one.id for one in await store.below(conn, child_id))}
        if not running.isdisjoint(own):
            return True
        return False if child is None or not older else vms.older_job(child.task_id, own)

    async def _params(
        self, item: Desired, prompt: ChildPrompt, *, parent_id: str, first: str | None = None
    ) -> dict[str, Any] | None:
        """`params` of a listed instruction; one this device does not hold is fetched as exactly the named event (`ref`
        its operation, `inbox.pull.Inbox.fetch`): at or below the position this device began the workgroup's scope at
        (ADR-538 section 6a: it loaded no history), and above its cursor, so no child waits for the events of other
        sessions before its request.
        A fetch that fails is said (`params_fetch_failed`); the wait of `_late` bounds it as before."""
        from agent_runner.inbox.pull import FetchFailed, inbox_for  # noqa: PLC0415 - the inbox discovers this area

        async def stored() -> dict[str, Any] | None:
            async with store_session(self.env.db) as conn:
                own = await own_params(conn, prompt, parent_id=parent_id)
                return own or await params(
                    conn, self.env.storage_key, prompt, child_id=item.session_id, parent_id=parent_id, first=first
                )

        found = await stored()
        inbox = inbox_for(self.env.context)
        if found is not None or inbox is None:
            return found
        try:
            await inbox.fetch(item.wg_id, ("operation.params",), ref=prompt.operation_id, ahead=True)
        except FetchFailed as exc:
            self.line(f"params_fetch_failed child_session_id={item.session_id} operation_id={prompt.operation_id}"
                      f" error={exc}")  # fmt: skip
            return None
        return await stored()

    async def _overdue(self, item: Desired) -> None:
        """A listed child whose request this device cannot take (not arrived, or not its parent's): after
        `PARAMS_WAIT_S` after a pull since its first sight drained the workgroup's scope, or after `PARAMS_CEILING_S`
        since its first sight when the scope never drains, it fails it like a child it never started
        (`agent_start_failed`, `controller.Subagents.orphan`), so nothing hangs: the hub releases the booking and the
        parent's request fails."""
        waited = self._late(item.session_id, item.wg_id)
        if waited is None:
            return
        self.line(f"request_missing child_session_id={item.session_id} waited_s={waited:g}")
        await self.c.orphan(item)

    def _late(self, key: str, wg_id: str) -> float | None:
        """The wait after which the params event of `key` (a placed child's request: the child's ID; a further
        instruction: its operation ID) counts as missing (`_overdue`), None while it may still come; the clocks of a
        missing one are dropped."""
        from agent_runner.inbox.pull import inbox_for  # noqa: PLC0415 - the inbox discovers this area's consumer

        now = self.env.clock()
        sighted = self.sighted.setdefault(key, now)
        inbox = inbox_for(self.env.context)
        if key not in self.first_pull and inbox is not None:
            inbox.request()  # the pull whose drain starts the clock begins now, not with a hint of another kind
        first = self.first_pull.setdefault(key, -1 if inbox is None else inbox.started)
        if now - sighted >= PARAMS_CEILING_S:
            waited = PARAMS_CEILING_S  # the scope never drained: the outer bound ends the wait
        elif inbox is None or inbox.drained.get(wg_id, 0) <= first:
            return None  # the inbox has not reached the workgroup's head since it was listed: the event may come
        elif now - self.waiting.setdefault(key, now) < PARAMS_WAIT_S:
            return None
        else:
            waited = PARAMS_WAIT_S
        self._forget(key)
        return waited

    def _forget(self, key: str) -> None:
        """Drop the clocks of a placed child whose request was taken or that was failed, or of an instruction that was
        taken or refused (`_late`)."""
        self.waiting.pop(key, None)
        self.first_pull.pop(key, None)
        self.sighted.pop(key, None)

    async def _deliver(self, item: Desired, prompts: list[ChildPrompt]) -> None:
        parent_id = cast(str, item.parent_session_id)
        for prompt in prompts:
            if await self._under_way(prompt.operation_id):
                continue
            found = await self._params(
                item, prompt, parent_id=parent_id, first=chains(self.env.desired).get(item.session_id)
            )
            if found is None:
                waited = self._late(prompt.operation_id, item.wg_id)
                if waited is None:
                    return  # its event has not arrived yet: the next reconcile looks again, in order
                # never arrived, or dropped before the hub listed it: it can never be handed over
                self.line(f"params_missing child_session_id={item.session_id} operation_id={prompt.operation_id}"
                          f" waited_s={waited:g}")  # fmt: skip
                await self._answer(prompt.operation_id, item.session_id, REFUSED_STEP, code=MISSING_CODE)
                continue
            self._forget(prompt.operation_id)
            if found["type"] == REQUEST:
                # the child runs: its start took the request before the hub saw the acceptance
                await self._answer(prompt.operation_id, item.session_id, ACCEPTED)
                continue
            if item.session_id not in listed_here(self.env.desired, apart=True):
                continue  # its parent runs here: the operation's executor hands it over itself (`instruct`)
            async with self.env.transaction() as conn:
                await instructions.add(
                    conn,
                    operation_id=prompt.operation_id,
                    child_id=item.session_id,
                    parent_id=parent_id,
                    actor_id=prompt.triggered_by,
                    created_at=datetime.fromtimestamp(self.env.wall(), UTC),
                )
            try:
                # still listed, so the hub knows no acceptance: one marked as handed over may be of a daemon that ended
                # before it registered it (PR 3021), and a guest that has it answers so (`turns.Turns._hand_over`)
                await self.c.turns.hand_over_waiting(
                    _Op(prompt.operation_id, prompt.triggered_by),
                    parent_id,
                    item.session_id,
                    str(found["prompt"]),
                    resumed=True,
                )
            except OperationFailed as failed:
                self.line(f"hand_over_failed child_session_id={item.session_id} code={failed.code}"
                          f" retryable={int(failed.retryable)}")  # fmt: skip
                if failed.retryable:
                    return  # the next reconcile tries again, in order
                await self._answer(prompt.operation_id, item.session_id, REFUSED_STEP, code=failed.code)
                continue
            await self._answer(prompt.operation_id, item.session_id, ACCEPTED)
            self.line(f"handed_over child_session_id={item.session_id} operation_id={prompt.operation_id}")

    async def close(self) -> None:
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415 - the work VM area is optional here

        pending = list(self.placing.values())
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        vms = workvm_service.existing(self.env.context)
        if vms is not None:
            await vms.stop_older()  # the questions of `report_jobs`
