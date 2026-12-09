"""Outbox item `child_prompt` (ADR-631 section 7): an instruction of a child whose parent runs on another device,
routed by the parent's device (`routed`), handed over by the child's device (`accepted`) or refused for good by it
(`refused`, with its `code`).

`device:session`, as for `session_release`: step `routed` comes only from the device the operation's session (the
parent) runs on, the steps `accepted` and `refused` only from the device the child (`session_id`) runs on; an unknown
operation or session is `404 not_found` (the operation is looked up for every step), another device `403 forbidden`, an
impossible device time `at` `request_invalid`. This base handler only checks the device time, the operation and the
pushing device and changes nothing itself: the routing, the acceptance and the refusal are done after it by
`agent_hub.operations.remote.handle`, the kind's extension in `agent_hub.operations.outbox` (ADR-631 implementation
step 4). `AGENT_HUB_CAPACITY_MOVE` gates only where the hub places a new child (`create_child`): this item, the
listings `remote_children` and `child_prompts` (`remote.listing`, `remote.placed`) always run, so a hub restarted with
the switch off still serves the children placed before, and `remote_children` keeps an ended child for an hour
(`remote.RECENT`). Its device state sends no `capacity_move` before implementation step 5.
"""

from __future__ import annotations

from agent_hub.errors import HubError
from agent_hub.outbox.base import ItemContext, moment, session_on_device
from agent_hub.outbox.bodies import ChildPromptBody


def handle(item: ItemContext, body: ChildPromptBody) -> None:
    """Check the item's device time, its operation and its pushing device (module docstring); nothing else changes."""
    moment(body.at)
    row = item.connection.execute("SELECT session_id FROM hub.operation WHERE id = %s", (body.operation_id,)).fetchone()
    if row is None:
        raise HubError("not_found")
    if body.step != "routed":
        session_on_device(item, body.session_id)
        return
    session_on_device(item, row[0])
    if item.connection.execute("SELECT 1 FROM hub.session WHERE id = %s", (body.session_id,)).fetchone() is None:
        raise HubError("not_found")
