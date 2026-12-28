"""What the `usage` items of one push share (rule E-87, ADR-1191): the rows of their sessions and the accesses these run
on, read once per push, before any item runs.

Each item used to read both in statements of its own, one wait for the server each. Now the two reads go out in the
pipeline of the lock of the device's stream row (`agent_hub.outbox.process._position`), as those of the `runtime` items
do (`agent_hub.outbox.runtime`): they lock nothing, and the server runs each one with its own snapshot once the lock is
held.

- Nothing the push itself does may change what was read: the reads are made only for a part whose items are all of the
  kinds of `KEEPING`, none of which writes a session's row or its order of a model access. In every other part each
  item reads for itself, as before (`agent_hub.outbox.base.session_facts`, `agent_hub.models.limits.success`).
- Whether the session runs on the pushing device is still judged when the item runs.
- A session the reads did not find is looked up again by its item.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from uuid import UUID

from agent_hub.models import limits
from agent_hub.outbox.base import PushContext, session_facts_sent
from agent_hub.outbox.bodies import EventBody, MetricsBody, RuntimeBody, UsageBody

KEEPING = (EventBody, MetricsBody, RuntimeBody, UsageBody)
"""The bodies of the kinds whose handlers change no session row and no order of a model access."""


def usage_bodies(parsed: Mapping[int, object]) -> list[UsageBody]:
    """The `usage` items among the checked bodies `parsed` of a part; none when one of its items may change what they
    read. A body that did not parse counts as such an item: its push is no common one."""
    if not all(isinstance(body, KEEPING) for body in parsed.values()):
        return []
    return [body for body in parsed.values() if isinstance(body, UsageBody)]


def prepare_sent(push: PushContext, bodies: list[UsageBody]) -> Callable[[], None]:
    """Send the reads for the push's `usage` items `bodies` (`usage_bodies`, at least one); the returned call takes
    their answers into the push. The access is read for the items that name output tokens: only an answered request
    asks for it (`agent_hub.models.outbox.usage_item`)."""
    facts = session_facts_sent(push.connection, sorted({body.session_id for body in bodies}))
    answered = sorted({UUID(body.session_id) for body in bodies if body.delta.output_tokens > 0})
    placed = limits.placed_sent(push.connection, answered) if answered else None

    def read() -> None:
        push.facts = facts()
        if placed is not None:
            push.placed = placed()

    return read
