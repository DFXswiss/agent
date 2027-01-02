"""Outbox item `session_transition` (03-api.md section 6.1): session row, transition, task derivation and frames.

The step itself is `agent_hub.sessions.transitions.apply` (HUB-09) with the device as reporter: it checks
`device:session` (`404 not_found` for an unknown session, `403 forbidden` for a session of another device), the reason
of the state and the state machine (`400 request_invalid` for a refused step, which the push acknowledges as
`rejected`, the result names the hub's state of the session, HOT-44); the current state again changes no state, only
what it says of the VM (`_correct_vm`) or the wait. A
transition with `resync` (HOT-44) is the runner's full current state after such a refusal: the hub takes it from
every state that has not begun to end (`agent_hub.sessions.derive.resync_step`). `at` is the device clock, the
receive time is the push's. A transition that names its VM (`vm_id`, ADR-075: a workgroup may have several VMs on
a device) sets `session.vm_id` unless that VM is known as another device's or another workgroup's; otherwise, on a
device without the feature `vm.choice` (one VM per workgroup), an open session without a VM takes the active VM of
its device and workgroup (`handlers_vm.link_session_vm`). `wait_until` and `dfx_choice` (KOR-50) are stored with a
`suspended` transition of reason `model_quota_exhausted` only. `jobs` (ADR-631 section 5) is stored for a child that
runs on another device than its parent (`agent_hub.operations.remote.jobs`).

The steps of a start may come ahead of the queue (`agent_hub.outbox.ahead`). The one that comes second - from the queue,
or from such a push whose answer was lost - is found among the session's transitions and changes nothing: neither the
state nor the VM or the jobs. It is answered `replayed` (`ItemContext.taken`), or `ok` while the session is still in the
state of the step. One thing it still brings: the VM of an open session that has none (`_fill_vm`). A VM from the pool
belongs to no workgroup at the hub until its own `vm_state` comes with the queue, so a `vm_ready` ahead of that item
cannot name it, and the copy behind the item can. The copy of the step the session is still in also corrects the VM of a
start that was set up again on another one.

ADR-631: the `stopping` and `stopped` with `device_short` of a cut session name the cut turn's prompt
(`prompt_event_id`, recorded by `apply`). Before the push takes the audit lock (`prepare`, called by
`agent_hub.outbox.process`), the room of a task with `move_after_turn` whose session reports `idle` is computed
(`agent_hub.capacity.rebalance.prepare_after_turn`), and for a `stopped` or `failed` the
room of the next session of a session a move released (`prompts.move_plan`), so the transition only re-reads the
bookings under its locks.

A transition of a push leaves the derivation of its task to the push (`ItemContext.owes`), which derives the tasks of
its transitions together (`agent_hub.outbox.process`, rule 3b); one that ends the session, or whose `idle` may ask for a
move, derives it itself (`apply`, `later`).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from psycopg import Cursor

from agent_hub.capacity import rebalance
from agent_hub.device.features import VM_CHOICE
from agent_hub.loki import claims
from agent_hub.operations import remote
from agent_hub.outbox.base import ItemContext, PushContext, moment
from agent_hub.outbox.bodies import RawItem, SessionTransitionBody
from agent_hub.outbox.handlers_vm import link_session_vm
from agent_hub.sessions import prompts, rows
from agent_hub.sessions.derive import FINAL
from agent_hub.sessions.transitions import apply

AFTER_TURN = "after_turn"
MOVE = "move"
VM_READY = "vm_ready"
"""The first step of a start that names a VM."""
SET_VM = (
    "UPDATE hub.session s SET vm_id = %s WHERE s.id = %s AND s.device_id = %s AND NOT EXISTS (SELECT 1"
    " FROM hub.vm v WHERE v.id = %s AND (v.device_id <> s.device_id OR v.wg_id IS DISTINCT FROM s.wg_id))"
)
FILL_VM = SET_VM + " AND s.vm_id IS NULL AND s.ended_at IS NULL RETURNING s.org_id"
"""`SET_VM` for a session without a VM alone, by its primary key. Nothing ever takes the VM of a session away, so a late
copy of a step cannot bring a former one back with it."""
CORRECT_VM = SET_VM + " AND s.vm_id IS DISTINCT FROM %s RETURNING s.org_id"
"""`SET_VM` for a session with another VM or none, for the newest step alone (`_correct_vm`)."""


def session_of(raw: RawItem) -> UUID | None:
    """The session a `session_transition` names, as its unchecked body says; None for every other item and for a
    `session_id` that is none."""
    given = raw.body.get("session_id")
    if raw.item_kind != "session_transition" or not isinstance(given, str):
        return None
    try:
        return UUID(given)
    except ValueError:
        return None


def prepare(push: PushContext, items: Sequence[RawItem]) -> None:
    """Before the push takes the audit lock (`agent_hub.outbox.process`, ahead of every item, as
    an earlier item of the same push may hold the audit lock already; the push's own row of `hub.device_stream` is
    locked by then): the rooms its session transitions need (module
    docstring), by kind and session in `push.rooms`. Only for sessions of the pushing device; an item whose body is
    not a transition - also a `session_id` or `state` that is no string, which the body is not checked for yet - is
    skipped here and left to its handler's check (`request_invalid` for that item only). The sessions are read once for
    all items, with the task of each (`push.tasks`)."""
    steps = [(session, raw.body.get("state")) for raw in items if (session := session_of(raw)) is not None]
    if not steps:
        return
    push.device_row()  # read for every step that is stored (`handle`), here ahead of the lock
    push.tasks = dict(
        push.connection.execute(
            "SELECT id, task_id FROM hub.session WHERE id = ANY(%b::uuid[]) AND device_id = %s",
            (sorted({session for session, _state in steps}), push.device),
        ).fetchall()
    )
    for session, state in steps:
        if session not in push.tasks or not isinstance(state, str) or (state != "idle" and state not in FINAL):
            continue
        session_id = str(session)
        if state == "idle":
            push.rooms[(AFTER_TURN, session_id)] = rebalance.prepare_after_turn(
                push.connection, session_id, push.now, online=push.online_seconds
            )
        else:
            # the end of a session a move released: the room of its next session
            push.rooms[(MOVE, session_id)] = prompts.move_plan(push.connection, session_id, push.now)


def _fill_vm(item: ItemContext, body: SessionTransitionBody, *, newest: bool) -> None:
    """Give an open session that has no VM the one the second copy of a step names, and show it (`FILL_VM`).

    `newest`: the session is still in the state of the step. The copy the queue brings of such a step after `vm_ready`
    also takes the place of another VM (`CORRECT_VM`): a start that was set up again on another VM
    (`agent_runner.sessions.start.restart`) names the new one from its next step on, and the copy of `vm_ready` may have
    given the session the old one. Nothing newer of the device was taken then: a later step would have moved the
    session on, and a report of the same state again (`resync`) comes with the queue, behind this copy. A copy of
    `vm_ready` has no older step that named a VM, and one ahead of the queue may be older than what the queue brings."""
    if body.vm_id is None:
        return
    if newest and not item.push.ahead and body.state != VM_READY:
        _correct_vm(item, body)
        return
    values = (body.vm_id, body.session_id, item.device, body.vm_id)
    filled = item.connection.execute(FILL_VM, values).fetchone()
    if filled is not None:
        item.effects.org_frame(filled[0], "session", rows.session_frame(item.connection, body.session_id))


def _correct_vm(item: ItemContext, body: SessionTransitionBody) -> None:
    """Give a session the VM the report of the state it is in names (`CORRECT_VM`), and show it when it is another
    one."""
    _show_correction(item, body, _send_correction(item, body))


def _send_correction(item: ItemContext, body: SessionTransitionBody) -> Cursor[Any]:
    """The write of `_correct_vm`, its answer not read yet: in a pipeline it goes out with the writes beside it."""
    values = (body.vm_id, body.session_id, item.device, body.vm_id, body.vm_id)
    return item.connection.execute(CORRECT_VM, values)


def _show_correction(item: ItemContext, body: SessionTransitionBody, correction: Cursor[Any]) -> None:
    """Show the session when the write gave it another VM. Its frame names the same newest transition as the frame of
    the step itself, which `apply` read before: `vm_corrected` tells the page which of the two is the newer one, in
    whatever order they arrive."""
    corrected = correction.fetchone()
    if corrected is not None:
        frame = {**rows.session_frame(item.connection, body.session_id), "vm_corrected": True}
        item.effects.org_frame(corrected[0], "session", frame)


def handle(item: ItemContext, body: SessionTransitionBody) -> None:
    """Apply the reported transition and keep its frames and signals for after the commit."""
    session_id = str(body.session_id)
    prepared = item.push.rooms.get((AFTER_TURN, session_id)) if body.state == "idle" else None
    planned = item.push.rooms.get((MOVE, session_id)) if body.state in FINAL else None
    applied = apply(
        item.connection,
        body.session_id,
        body.state,
        body.reason,
        moment(body.at),
        received_at=item.now,
        reported_by=item.device,
        agent_version=body.agent_version,
        model_access=body.model_access,
        model_id=body.model_id,
        resets=body.resets(),
        wait=(None if body.wait_until is None else moment(body.wait_until), bool(body.dfx_choice)),
        resync=bool(body.resync),
        restored_object=body.restored_object,
        cut_prompt=body.prompt_event_id,
        after_turn=prepared,
        move_plan=planned,
        clock=item.push.clock,
        ahead=item.push.ahead,
        later=item.push.settling,
        task_id=item.push.tasks.get(UUID(session_id)),
    )
    item.owes = None if applied.owes is None else (applied.owes, body.state, applied.turn)
    if applied.taken or applied.repeated:
        # stored when it came first; `repeated`: the session is still there, `ok`. Its VM and jobs may have changed
        # since, so they stay
        item.taken = applied.taken
        _fill_vm(item, body, newest=applied.repeated)
        return
    item.effects.extend(applied.effects)
    # ADR-775 section 3: a transition the device wrote after its claim of a start outside the permitted access closes it
    # - only one that changed the state: the current state again (a resync report, `_rewait`) stores no model access
    device = item.push.device_row()  # once per push, before the pipeline: this part holds the audit lock (ADR-5802)
    correction = None
    with item.connection.pipeline():  # no answer is read before its end, so both writes cost one wait
        if applied.changed:
            claims.answered(item.connection, item.device, body.session_id, body.state, item.origin_seq)
        if body.vm_id is not None:
            correction = _send_correction(item, body)
        elif device is not None and VM_CHOICE not in device.features:
            link_session_vm(item, body.session_id)
    if correction is not None:
        _show_correction(item, body, correction)
    if body.jobs is not None:
        remote.jobs(item.connection, body.session_id, body.jobs, item.now)  # ADR-631 section 5
