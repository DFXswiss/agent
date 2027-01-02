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
its device and workgroup (`handlers_vm.link_session_vm`). That VM is a report of what the device did, never an order: a
runner that announced `vm.named` confirms the VM the hub ordered with it, and another one is a defect the hub shows
(`_reported`, rule E-110); a runner before that chose the VM itself, and the hub accepts its report.
`wait_until` and `dfx_choice` (KOR-50) are stored with a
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

import logging
from collections.abc import Sequence
from typing import cast
from uuid import UUID

from agent_hub.capacity import rebalance
from agent_hub.device.features import VM_NAMED
from agent_hub.loki import claims
from agent_hub.operations import remote
from agent_hub.outbox.base import ItemContext, PushContext, moment
from agent_hub.outbox.bodies import RawItem, SessionTransitionBody
from agent_hub.outbox.handlers_vm import chooses_vms, link_session_vm
from agent_hub.scheduler import load, sessionvms
from agent_hub.sessions import prompts, rows
from agent_hub.sessions.derive import FINAL
from agent_hub.sessions.taskstate import Actor, audit, read_task
from agent_hub.sessions.transitions import apply

LOG = logging.getLogger("agent_hub.outbox")
AFTER_TURN = "after_turn"
MOVE = "move"
VM_READY = "vm_ready"
"""The first step of a start that names a VM."""
_CHOSEN = (
    "CASE WHEN s.vm_id IS NULL AND s.depth = 0 THEN (SELECT p.id"
    f" FROM {load.PINNED_FROM} JOIN hub.vm p ON p.id = t.placement_vm_id WHERE t.id = s.task_id"
    f" AND p.state <> 'deleted' AND NOT {sessionvms.foreign_sql('p', 's')} AND {load.PINNED}"
    " AND NOT EXISTS (SELECT 1 FROM hub.wg_vm_policy y WHERE y.wg_id = s.wg_id AND y.vm_per_task)) END"
)
"""The VM an operator chose for the session's task, while the device state orders it instead of the one the hub named
(`agent_hub.sessions.device_state`, `_vm_order`), else NULL. Its parameter is `load.pin_roles`."""
_REPORTED = (
    "UPDATE hub.session s SET vm_id = g.id, named_vm_id = CASE WHEN g.gone THEN s.named_vm_id"
    f" WHEN NOT g.ordered THEN g.id ELSE COALESCE({_CHOSEN}, s.named_vm_id, g.id) END"
    " FROM (SELECT r.id, r.device_id,"
    f" EXISTS (SELECT 1 FROM hub.vm d WHERE d.id = r.id AND {sessionvms.retired_sql('d')}) AS gone,"
    f" EXISTS (SELECT 1 FROM hub.device f WHERE f.id = r.device_id AND '{VM_NAMED}' = ANY(f.features)) AS ordered"
    " FROM (SELECT %s::text AS id, %s::uuid AS device_id) r) g"
    " WHERE s.id = %s AND s.device_id = g.device_id AND NOT EXISTS (SELECT 1"
    f" FROM hub.vm v WHERE v.id = g.id AND {sessionvms.foreign_sql('v', 's')})"
)
_ANSWER = (
    " RETURNING s.org_id, s.task_id, CASE WHEN NOT g.gone AND s.named_vm_id <> g.id AND g.id IS DISTINCT FROM"
    " (SELECT b.vm_id FROM hub.session b WHERE b.id = s.id) THEN s.named_vm_id END,"
    " g.id IS DISTINCT FROM (SELECT b.vm_id FROM hub.session b WHERE b.id = s.id)"
)
"""The third column is the VM the hub ordered, only where a runner that obeys the order reports another one than it
reported before (`_reported`); the fourth says whether the session had another VM or none before (`_correct_vm`). The
subqueries read the session as it was before the statement."""
SET_VM = _REPORTED + _ANSWER
"""The VM the device reports for the session: a fact after the event, no order. The order is `hub.session.named_vm_id`:

- a runner that announced `vm.named` only confirms it, so another VM in its report never changes it (rule E-110). While
  the session has no VM the device state orders the one an operator chose (`_CHOSEN`): the first report stores that one
  as the order, whichever VM it names, and is compared with it. Any other `task.placement_vm_id` is no order;
- a runner before ADR-5880 chooses the VM itself, and the hub's name follows its report;
- a report of a deleted or replaced VM leaves the one named after it (`agent_hub.scheduler.vmnames.follow`)."""
FILL_VM = _REPORTED + " AND s.vm_id IS NULL AND s.ended_at IS NULL" + _ANSWER
"""`SET_VM` for a session without a VM alone, by its primary key. Nothing ever takes the VM of a session away, so a late
copy of a step cannot bring a former one back with it."""
CORRECT_VM = _REPORTED + " AND s.vm_id IS DISTINCT FROM g.id" + _ANSWER
"""`SET_VM` for a session with another VM or none, for the newest step alone (`_correct_vm`)."""
NOT_ORDERED = "session.vm_not_ordered"
SHOWN_SQL = (
    f"SELECT 1 FROM hub.audit WHERE session_id = %s AND action = '{NOT_ORDERED}' AND detail->>'reported_vm_id' = %s"
    " LIMIT 1"
)
"""Whether the hub showed this VM for the session already, by the index `audit_vm_not_ordered` of these rows alone."""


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
        _correct_vm(item, body, CORRECT_VM)
        return
    found = _reported(item, body, FILL_VM)
    if found is not None:
        item.effects.org_frame(found[0], "session", rows.session_frame(item.connection, body.session_id))


def _correct_vm(item: ItemContext, body: SessionTransitionBody, statement: str) -> None:
    """Give a session the VM the report of the state it is in names (`CORRECT_VM`, or `SET_VM` with the step itself),
    and show it when it is another one. Its frame names the same newest transition as the frame of the step itself,
    which `apply` read before: `vm_corrected` tells the page which of the two is the newer one, in whatever order they
    arrive."""
    found = _reported(item, body, statement)
    if found is not None and found[1]:
        frame = {**rows.session_frame(item.connection, body.session_id), "vm_corrected": True}
        item.effects.org_frame(found[0], "session", frame)


def _reported(item: ItemContext, body: SessionTransitionBody, statement: str) -> tuple[UUID, bool] | None:
    """Store the VM the device reports (`SET_VM`, `FILL_VM`, `CORRECT_VM`); the session's organization and whether the
    session had another VM or none before, None when the statement changed nothing.

    Another VM than the ordered one from a runner that obeys the order is a defect of that runner: the order stays, and
    the hub shows it once per session and VM, however the reports alternate (`SHOWN_SQL`), as the audit row
    `session.vm_not_ordered` and in its log. `apply` holds the global audit lock and the task already (`lock_task`), so
    the row waits for nothing and no other push writes the same one."""
    row = item.connection.execute(statement, (load.pin_roles(), body.vm_id, item.device, body.session_id)).fetchone()
    if row is None:
        return None
    org, task_id, ordered, other = row
    shown = ordered is None or item.connection.execute(SHOWN_SQL, (body.session_id, body.vm_id)).fetchone() is not None
    task = None if shown else read_task(item.connection, task_id)
    if task is not None:
        LOG.warning("session.vm_not_ordered session=%s ordered=%s reported=%s", body.session_id, ordered, body.vm_id)
        audit(
            item.connection,
            Actor("device", UUID(str(item.device))),
            NOT_ORDERED,
            task,
            item.now,
            detail={"ordered_vm_id": ordered, "reported_vm_id": body.vm_id},
            session_id=UUID(body.session_id),
            device_id=UUID(str(item.device)),
        )
    return cast(UUID, org), bool(other)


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
    )
    item.owes = None if applied.owes is None else (applied.owes, body.state, applied.turn)
    if applied.taken or applied.repeated:
        # stored when it came first; `repeated`: the session is still there, `ok`. Its VM and jobs may have changed
        # since, so they stay
        item.taken = applied.taken
        _fill_vm(item, body, newest=applied.repeated)
        return
    # ADR-775 section 3: a transition the device wrote after its claim of a start outside the permitted access closes it
    # - only one that changed the state: the current state again (a resync report, `_rewait`) stores no model access
    if applied.changed:
        claims.answered(item.connection, item.device, body.session_id, body.state, item.origin_seq)
    item.effects.extend(applied.effects)
    if body.vm_id is not None:
        _correct_vm(item, body, SET_VM)
    elif not chooses_vms(item.connection, item.device):
        link_session_vm(item, body.session_id)
    if body.jobs is not None:
        remote.jobs(item.connection, body.session_id, body.jobs, item.now)  # ADR-631 section 5
