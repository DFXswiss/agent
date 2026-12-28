"""The hand-over of the hub's orders to the device of the responsible task's newest main session (ADR-1088 section 6;
feature `auto_fix_conflicts`).

- `GET /v1/device/fix-orders` (`device:wg`): the open orders (`ordered`, `handed`) of the tasks whose newest main
  session runs on the calling device, in the workgroups it serves: `{id, task_id, session_id, priority, prompt_id, text,
  chat, rehand_after_s, hold_s}`. The text is the hub's (section 5); `chat` `{repo, number, head_sha, base_ref,
  base_sha}` the facts of the sealed chat event the device writes with the hand-over; `prompt_id` is derived from the
  order and the session (`prompt_id`), so a repeated hand-over to the same session is the same prompt and the guest
  takes it once, and a session the hub woke for the same order gets a prompt of its own; `rehand_after_s`
  (`store.REHAND_AFTER_S`) after which the device hands a handed, not taken order again, and `hold_s` (`store.HOLD_S`)
  the longest it holds a person's prompt back behind it. The hub sends the content-free hint `fix_order_now` when it
  makes or re-opens an order.
- `POST /v1/device/fix-orders/{id}` (`device:wg`): `{outcome, session_id, code}`, the outcome of an order of the
  device's sessions with the order's session every time: `handed`, `taken` (the device reports the one link of the
  order's pull request told by that session in ADR-608's report, `told_session_id`; the hub marks no link), `lost`
  (ordered again for the next session, `lost`; the sweep wakes the task when its newest main session ended,
  `wake.wake`, never the request; while the pull request is no longer in effect, `off` or the feature off, it ends
  `outdated` instead), `refused` (only it with the guest's `code`, e.g. `guest_unsupported`: the order ends
  `lost/undelivered`, told once); answers `{state}`. An order of another device's session is `404 not_found`; a
  `session_id` that is neither the task's newest main session nor the one the order was handed to is `400
  request_invalid` at `/session_id`; an order that is not open, or a repeated outcome, changes nothing. The audit rows
  are appended last (`store.Decision.held`).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.audit.recorder import unchanged
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.sessions.effects import Effects

from . import pulls as port
from . import store
from .models import OutcomeRequest

OPEN_OF_DEVICE = (
    f"SELECT {', '.join('f.' + c.strip() for c in store.COLUMNS.split(','))}, n.id, t.wg_id FROM hub.pr_fix f"
    " JOIN hub.task t ON t.id = f.task_id JOIN LATERAL (SELECT s.id, s.device_id FROM hub.session s"
    " WHERE s.task_id = f.task_id AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1) n ON true"
    " WHERE f.state IN ('ordered', 'handed') AND n.device_id = %s AND t.state <> 'closed'"
    " ORDER BY f.ordered_at, f.id LIMIT 100"
)


def prompt_id(order_id: UUID, session_id: UUID) -> UUID:
    """The prompt ID of an order handed to a session (ADR-1088 section 6): a UUIDv7 with the order's time and, as its
    random part, the first bits of SHA-256 over the order's and the session's IDs - the same for every hand-over to
    that session and another one for every other session."""
    digest = hashlib.sha256(order_id.bytes + session_id.bytes).digest()
    value = int.from_bytes(order_id.bytes[:6] + digest[:10], "big")
    value = (value & ~(0xF << 76)) | (0x7 << 76)  # version 7
    value = (value & ~(0x3 << 62)) | (0x2 << 62)  # the variant of RFC 9562
    return UUID(int=value)


def fix_orders(connection: store.Connection, view: Callable[[], DeviceView], device: UUID) -> dict[str, Any]:
    """`{orders}` of `GET /v1/device/fix-orders` (module docstring). The device's view is read after the orders and
    pull requests it admits (`contexts.routes._device_facts`), and only when there is one."""
    state = port.bound()
    rows = connection.execute(OPEN_OF_DEVICE, (device,)).fetchall()
    found = [(store.Order(*row[:19]), cast(UUID, row[19]), str(row[20])) for row in rows]
    known = {} if state is None else state.pulls(connection, [order.pull_id for order, _session, _wg in found])
    if not known:
        return {"orders": []}
    seen = view()
    answer = []
    for order, session, wg in found:
        pull = known.get(order.pull_id)
        if pull is None or not seen.reads_wg(wg):
            continue  # the central state lost the pull request, or the workgroup is none of the device's
        answer.append(
            {
                "id": str(order.id),
                "task_id": str(order.task),
                "session_id": str(session),
                "priority": store.PRIORITY,
                "prompt_id": str(prompt_id(order.id, session)),
                "text": order.text,
                "chat": {
                    "repo": pull.repo,
                    "number": pull.number,
                    "head_sha": order.head_sha,
                    "base_ref": order.base_ref,
                    "base_sha": order.base_sha,
                },
                "rehand_after_s": store.REHAND_AFTER_S,
                "hold_s": store.HOLD_S,
            }
        )
    return {"orders": answer}


def outcome(
    connection: store.Connection,
    view: DeviceView,
    device: UUID,
    order_id: UUID,
    body: OutcomeRequest,
    *,
    now: datetime,
    switches: Switches,
    effects: Effects,
) -> tuple[dict[str, Any], list[str]]:
    """`POST /v1/device/fix-orders/{id}` (module docstring): the answer and the events audited.

    An outcome that changes nothing by the order's first read - a repeated one, or one of an order that is not open -
    is answered from that read and takes no lock: a row lock is a write of the transaction, whose commit waits for a
    flush of the write-ahead log (ADR-1191 section 4), and such an outcome writes nothing else. Its answer is the order
    as that read saw it, the state a request a moment earlier would have locked; an outcome that changes the order
    locks it and decides on the locked row, as before."""
    order = store.order_of(connection, order_id)
    if order is not None and not unchanged_by(order, body):
        store.hold(connection, order.pull_id, order.org_id, wait=True)  # the decision row first, then the order
        order = store.order_of(connection, order_id, lock=True)
    newest = None if order is None else store.newest_session(connection, order.task)
    wg = None if order is None else connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (order.task,))
    wg_id = None if wg is None else cast(tuple[Any, ...], wg.fetchone())[0]
    if order is None or newest is None or newest[2] != device or not view.reads_wg(str(wg_id)):
        raise HubError("not_found")
    if unchanged_by(order, body):
        unchanged()  # a repeated outcome, or one of an order that is not open: nothing changes, nothing is audited
        return {"state": order.state}, []
    session = UUID(body.session_id)  # the order's session, with every outcome (ADR-1088 section 13)
    if session not in (newest[0], order.session_id):
        # an outcome names the session the order was handed to, which is the task's newest main session or, after a
        # newer one started, the one it was handed to before: another session is no outcome of this order
        raise HubError("request_invalid", detail={"pointers": ["/session_id"]})
    # the audit rows are held and appended last, so the request holds the audit lock only until its commit
    decision = store.Decision(connection, now, switches, effects, actor=("device", device, device), held=[])
    if body.outcome == "handed":
        order = store.set_row(connection, order, state=store.HANDED, session_id=session, handed_at=now)
        decision.audit(order, store.HANDED)
    elif body.outcome == "taken":
        order = store.set_row(
            connection, order, state=store.TAKEN, session_id=session, taken_at=now, handed_at=order.handed_at or now
        )
        decision.audit(order, store.TAKEN)
    elif body.outcome == "lost":
        order = lost(decision, order)
    else:  # refused
        order = store.set_row(
            connection, order, state=store.LOST, reason=store.UNDELIVERED, error_code=body.code, ended_at=now
        )
        decision.audit(order, store.LOST, body.code)
        store.notify(decision, order)
    decision.flush()
    return {"state": order.state}, decision.events


def unchanged_by(order: store.Order, body: OutcomeRequest) -> bool:
    """Whether the outcome changes nothing: the order is not open, or a `handed` repeats its state."""
    return order.state not in store.OPEN or (body.outcome == "handed" and order.state == store.HANDED)


def lost(decision: store.Decision, order: store.Order) -> store.Order:
    """`lost`: the order is `ordered` again for the next session, audited `lost`, and marked never checked
    (`checked_at` null), so the sweep's next pass looks at it first and wakes the task when its newest main session
    ended (`wake`, ADR-1088 section 6a); the request starts no session (ADR-1191 section 4). While the pull request is
    no longer in effect (`off`, or the feature off) it ends `outdated` instead (section 7)."""
    connection = decision.connection
    reopened = store.set_row(connection, order, state=store.ORDERED, session_id=None, handed_at=None, checked_at=None)
    decision.audit(reopened, store.LOST)
    if not store.in_effect(connection, decision.switches, order.pull_id):
        store.end(decision, [reopened], (store.ORDERED,), store.OUTDATED)
        return cast(store.Order, store.order_of(connection, order.id))
    store.hint(decision, order.task)  # a session that runs already (a newer one) fetches it at once
    return reopened
