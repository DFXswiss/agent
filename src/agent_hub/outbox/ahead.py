"""The steps of a start ahead of the device's outbox (ADR-048, amendment "a start passes the backlog").

A runner creates the guest session of a start only after the hub took the session's `vm_ready` (ADR-2928). That step
stood in the device's outbox behind every older item, so on a device whose outbox ran half an hour behind every start
waited half an hour. The runner therefore sends the steps of the start, `vm_assigning` and `vm_ready`, once more in a
push of their own (`ahead`), which names nothing else, and they stay in the outbox as well.

- **Nothing of the queue changes.** The push does not move the stream position, writes no receipt and never asks for an
  item that is missing before it: the order check of `agent_hub.outbox.process` (rule 1) holds for the queue as before.
  It reads the position only to name it in its answer (`POSITION`), without a lock on the device's stream row, so
  neither push waits for the other.
- **The order within the session stays.** `process` takes the steps of one session in the order of their `origin_seq`
  through the same handlers as the queue, in one transaction; the runner leaves out none that the hub has not
  acknowledged.
- **Nothing counts twice.** When a step comes again - with the queue, or because the answer of this push was lost - the
  hub finds it among the session's transitions by its state and its device time and changes nothing
  (`agent_hub.sessions.transitions.taken`). While the session is still in the state of the step it is answered `ok`,
  else `replayed`, which says only that the hub has it: the session may have ended since, and the runner reads its state
  (`agent_runner.sync.confirm`).
- **A withdrawn session stays withdrawn.** The state machine refuses the step of a session the hub ended, or placed on
  another device; the answer names the hub's state. Nothing is stored or audited for it here: its item in the queue is
  refused and audited as before.
- **It says nothing of the device's delay** (`hub.session_transition.ahead`, `agent_hub.failover.watchdog.LAG_SQL`).

The session waits for the answer, as it waits for the one to a registered operation, so the push takes its turn with
those (`agent_hub.audit.turns.REGISTRATIONS`) and not behind the pushes of all devices.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from agent_hub.clock import Clock
from agent_hub.errors import HubError
from agent_hub.outbox.base import Connection, ItemContext, PushContext
from agent_hub.outbox.bodies import RawItem
from agent_hub.outbox.process import Outcome, Result, keep, run_item

KIND = "session_transition"
STATES = ("vm_assigning", "vm_ready")
"""The steps of a start up to the one the runner waits for (`agent_runner.sync.confirm.CONFIRMED_BY`)."""
POSITION = "SELECT last_origin_seq FROM hub.device_stream WHERE device_id = %s"
"""The stream position the answer names (`acked_through`), unchanged by this push."""


def check(items: Sequence[RawItem]) -> None:
    """`400 request_invalid` unless the items are steps of `STATES` of one session, each once and in their order."""
    sessions = {str(item.body.get("session_id")) for item in items}
    steps = [item.body.get("state") for item in items]
    numbers = [item.origin_seq for item in items]
    if (
        any(item.item_kind != KIND or "resync" in item.body for item in items)
        or len(sessions) != 1
        or steps != [state for state in STATES if state in steps]
        or numbers != sorted(set(numbers))
    ):
        raise HubError("request_invalid")


def process(
    connection: Connection, device: UUID, items: Sequence[RawItem], *, now: datetime, root_key: bytes, clock: Clock
) -> Outcome:
    """Take the checked steps in the caller's transaction (module docstring)."""
    push = PushContext(connection=connection, device=device, now=now, root_key=root_key, clock=clock, ahead=True)
    row = connection.execute(POSITION, (device,)).fetchone()
    outcome = Outcome(acked_through=0 if row is None else int(row[0]), results=[])
    for raw in items:
        item = ItemContext(push=push, origin_seq=raw.origin_seq, item_kind=raw.item_kind)
        refusal = run_item(item, raw)
        if refusal is not None:
            outcome.results.append(Result(raw.origin_seq, "rejected", refusal.code, refusal.state))
            continue
        outcome.results.append(Result(raw.origin_seq, item.status))
        keep(outcome, item)
    return outcome
