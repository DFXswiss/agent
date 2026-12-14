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
  device's sessions with the order's session every time: `handed`, `taken` (counts as told for ADR-608), `lost`
  (ordered again for the next session, which the hub wakes, `wake.wake`), `refused` (only it with the guest's `code`,
  e.g. `guest_unsupported`: the order ends `lost/undelivered`, told once); answers `{state}`. An order of another
  device's session is `404 not_found`; an order that is not open, or a repeated outcome, changes nothing.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.audit.recorder import unchanged
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.sessions.effects import Effects

from . import pulls as port
from . import store, wake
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


def fix_orders(connection: store.Connection, view: DeviceView, device: UUID) -> dict[str, Any]:
    """`{orders}` of `GET /v1/device/fix-orders` (module docstring)."""
    state = port.bound()
    rows = connection.execute(OPEN_OF_DEVICE, (device,)).fetchall()
    found = [(store.Order(*row[:19]), cast(UUID, row[19])) for row in rows if view.reads_wg(str(row[20]))]
    known = {} if state is None else state.pulls(connection, [order.pull_id for order, _session in found])
    answer = []
    for order, session in found:
        pull = known.get(order.pull_id)
        if pull is None:
            continue  # nothing bound, or the central state lost the pull request: nothing to hand
        answer.append(
            {
                "id": str(order.id),
                "task_id": str(order.task_id),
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
    online_seconds: int,
) -> tuple[dict[str, Any], list[str]]:
    """`POST /v1/device/fix-orders/{id}` (module docstring): the answer and the events audited."""
    order = store.order_of(connection, order_id)
    if order is not None:  # the pull request's decision row first, then the order (`store.hold`)
        store.hold(connection, order.pull_id, order.org_id, now, wait=True)
        order = store.order_of(connection, order_id, lock=True)
    newest = None if order is None else store.newest_session(connection, order.task_id)
    wg = None if order is None else connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (order.task_id,))
    wg_id = None if wg is None else cast(tuple[Any, ...], wg.fetchone())[0]
    if order is None or newest is None or newest[2] != device or not view.reads_wg(str(wg_id)):
        raise HubError("not_found")
    decision = store.Decision(connection, now, switches, effects, actor=("device", device, device))
    if order.state not in store.OPEN or (body.outcome == "handed" and order.state == store.HANDED):
        unchanged()  # a repeated outcome, or one of an order that is not open: nothing changes, nothing is audited
        return {"state": order.state}, []
    session = UUID(body.session_id)  # the order's session, with every outcome (ADR-1088 section 13)
    if body.outcome == "handed":
        order = store.set_row(connection, order, state=store.HANDED, session_id=session, handed_at=now)
        decision.audit(order, store.HANDED)
    elif body.outcome == "taken":
        order = store.set_row(
            connection, order, state=store.TAKEN, session_id=session, taken_at=now, handed_at=order.handed_at or now
        )
        decision.audit(order, store.TAKEN)
        _told(connection, order, session, now)
    elif body.outcome == "lost":
        order = store.set_row(connection, order, state=store.ORDERED, session_id=None, handed_at=None)
        decision.audit(order, store.LOST)
        wake.wake(decision, order, online_seconds=online_seconds)
        order = cast(store.Order, store.order_of(connection, order.id))
    else:  # refused
        order = store.set_row(
            connection, order, state=store.LOST, reason=store.UNDELIVERED, error_code=body.code, ended_at=now
        )
        decision.audit(order, store.LOST, body.code)
        store.notify(decision, order)
    return {"state": order.state}, decision.events


def _told(connection: store.Connection, order: store.Order, session: UUID, now: datetime) -> None:
    """A taken order counts as told for ADR-608 (section 6): the conflicts kept for the links the order's task watches
    (`store.task_links`; ADR-1137 maps no link tag to a pull request, I-3) are told to the session that took it, so
    `untold` and `blocked/conflict_untold` see it."""
    links = store.task_links(connection, order.task_id)
    if not links:
        return
    connection.execute(
        "UPDATE hub.pr_link_watch SET told_key = conflict_key, told_at = %s, told_session_id = %s"
        " WHERE state = 'conflict'"
        " AND (wg_id, epoch, tag) IN (SELECT * FROM unnest(%s::uuid[], %s::int[], %s::text[]))",
        (now, session, [link[0] for link in links], [link[1] for link in links], [link[2] for link in links]),
    )
    connection.execute(
        "DELETE FROM hub.pr_link_notice WHERE (wg_id, epoch, tag) IN"
        " (SELECT * FROM unnest(%s::uuid[], %s::int[], %s::text[]))",
        ([link[0] for link in links], [link[1] for link in links], [link[2] for link in links]),
    )
