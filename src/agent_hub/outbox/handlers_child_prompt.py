"""Outbox item `child_prompt` (ADR-631 section 7): an instruction of a child whose parent runs on another device,
routed by the parent's device (`routed`), handed over by the child's device (`accepted`) or refused for good by it
(`refused`, with its `code`).

`device:session`, as for `session_release`: step `routed` comes only from the device the operation's session (the
parent) runs on, the steps `accepted` and `refused` only from the device the child (`session_id`) runs on; an unknown
operation or session is `404 not_found` (the operation is looked up for every step), another device `403 forbidden`, an
impossible device time `at` `request_invalid`. A hub of this release places no child on another device and lists no
remote child and no child prompt (its device state sends no `capacity_move`), so a runner sends no such item to it; an
item that still arrives changes nothing. The routing, the acceptance and the refusal come with ADR-631 implementation
step 4 (`agent_hub.operations.remote`).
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
