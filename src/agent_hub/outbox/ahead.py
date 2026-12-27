"""What the `usage` and `metrics` items of one push read about sessions and VMs, read once per push before any item runs
(ADR-1191), as `agent_hub.outbox.runtime` does for the `runtime` items.

Each such item waited for its own reads: a `usage` item for its session's row and for the access the session runs on, a
`metrics` item for the VMs and the sessions it samples. `prepare_sent` sends them for all items in the pipeline behind
the lock of the device's stream row (`agent_hub.outbox.process._position`), where the push waits once for all.

- They lock nothing, and the server runs each with a snapshot of its own once the stream row is held.
- They are sent only for a part whose items are all of `KINDS`: none of these writes a session's row, a VM's row, a
  link of a pull request or the access a session runs on, so what was read stays what the item would read. A part with
  any other item, for example a transition of a session, leaves every item its own reads.
- A session or VM that is not found is read again by its item, which then decides over it.
- The owner of a work VM is not among them: it is read behind the push's claim of the work VM
  (`agent_hub.outbox.process.claim_workvms`), which comes after this pipeline.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from uuid import UUID

from agent_hub.models import limits
from agent_hub.outbox import handlers_metrics
from agent_hub.outbox.base import PushContext, facts_sent
from agent_hub.outbox.bodies import EventBody, MetricsBody, RuntimeBody, UsageBody

KINDS = (EventBody, MetricsBody, RuntimeBody, UsageBody)
"""The checked bodies of the items that change nothing `prepare_sent` reads."""


def applies(bodies: Collection[object]) -> bool:
    """Whether the reads of `bodies`, the checked bodies of a part (a refused body runs no handler and is left out), may
    go ahead (module docstring)."""
    return all(isinstance(body, KINDS) for body in bodies) and any(
        isinstance(body, MetricsBody | UsageBody) for body in bodies
    )


def prepare_sent(push: PushContext, bodies: Collection[object]) -> Callable[[], None]:
    """Send the reads for `bodies`, for which `applies` holds; the returned call takes their answers into the push."""
    usage = [body for body in bodies if isinstance(body, UsageBody)]
    metrics = [body for body in bodies if isinstance(body, MetricsBody)]
    vms, sampled = handlers_metrics.sampled(metrics)
    connection = push.connection
    facts = facts_sent(connection, {body.session_id for body in usage}) if usage else dict
    answered = {UUID(body.session_id) for body in usage if body.delta.output_tokens > 0}
    placed = limits.placed_sent(connection, answered, push.now) if answered else dict
    devices = handlers_metrics.vms_sent(connection, vms) if vms else dict
    sessions = handlers_metrics.sessions_sent(connection, sampled) if sampled else dict

    def read() -> None:
        push.facts, push.placed = facts(), placed()
        push.vms, push.sampled = devices(), sessions()

    return read
