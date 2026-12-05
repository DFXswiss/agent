"""Outbox item `child_prompt` (ADR-631 section 7): an instruction of a child whose parent runs on another device,
routed by the parent's device (`routed`) or handed over by the child's device (`accepted`).

A hub of this release places no child on another device and lists no remote child and no child prompt (its device
state sends no `capacity_move`), so a runner sends no such item to it. An item that still arrives is checked for its
device time and changes nothing. The routing, the acceptance and the checks of the pushing device come with ADR-631
implementation step 4 (`agent_hub.operations.remote`).
"""

from __future__ import annotations

from agent_hub.outbox.base import ItemContext, moment
from agent_hub.outbox.bodies import ChildPromptBody


def handle(item: ItemContext, body: ChildPromptBody) -> None:
    """Check the item's device time; nothing else changes (module docstring)."""
    del item
    moment(body.at)
