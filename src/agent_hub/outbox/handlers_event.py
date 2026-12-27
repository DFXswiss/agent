"""Outbox item `event` (03-api.md section 6.1): a device-authored event, appended with E1-E9.

The events of a part of a push are stored by the part itself, all together with their `origin_seq`s, before this
handler runs (`agent_hub.outbox.process`, rules 2a and 2b: with the last statements of the part, or first in a part of
nothing but events); the right `device:wg` is E5 and "the session belongs to the device" is E7 of their checks. This
handler only announces a newly stored event after the commit (live frame, device hints, signal `event.appended`); an
event that was already stored under its `id` (E9 replay) announces nothing.
"""

from __future__ import annotations

from typing import cast

from agent_hub.events.notify import announce
from agent_hub.events.store import StoredEvent
from agent_hub.outbox.base import ItemContext
from agent_hub.outbox.bodies import EventBody


def handle(item: ItemContext, _body: EventBody) -> None:
    """Announce the event of the push's event phase after the commit."""
    stored = cast(StoredEvent, item.stored)
    item.after.append(lambda: announce([stored]))
