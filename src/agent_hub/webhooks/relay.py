"""Store first, use afterwards: the relay of the stored GitHub deliveries to the readers of today (ADR-1937 4.5).

`POST /v1/github/webhooks` only verifies, stores the delivery whole (`store.store_raw`) and answers; nothing that uses a
delivery runs in its request. The job `webhooks.relay` (`agent_hub.webhooks.jobs`) hands each stored delivery on after
that commit, in the order of arrival, from the relay's position (`hub.github_delivery_relay`):

- a delivery of `deliveries.EVENTS` goes into the feed of the platform devices (`store.record`, its routed fields sealed
  as ADR-798 A1.3a says, `received_at` the delivery's own time of arrival) and, when it is new there, to the hub's
  pull reader (`agent_hub.pulls.handoff.hand_off_safely`, with the feed's `seq` as before);
- every other event is stored and handed to no reader of today (ADR-1937 section 4.2; using it is step 2);
- after the commit the reads the hand-off asked for go into the reader's dirty queue (`handoff.enqueue`), and every
  active platform device gets the content-free hint `github_events` once per `HINT_EVERY` relayed feed rows and at the
  end of a pass.

One delivery is one transaction: the feed row, the hand-off and the move of the position commit together, so each
stored delivery is handed on exactly once. A relay holds the try lock `store.RELAY_LOCK` and never waits for another
one (no statement of it waits for a lock another relay holds). A delivery the feed or the hand-off cannot take - an
error of the code, of a value or a constraint - is rolled back in a savepoint, logged (`webhooks.relay seq= failed`)
and counted (`hub.github_delivery_count` outcome `handoff_failed` by event, rule `agent-hub-github-handoff-failed`),
and the relay goes on: the delivery itself stays stored, and the reconciliation of the pull reader covers it. A
failure of the connection rolls the whole step back, so the next pass hands that delivery on again; a failed reader
never loses a stored delivery (ADR-1937 section 4.5).

A pass relays at most `PASS_LIMIT` deliveries; the job runs every `PASS_SECONDS`. A delivery that is relayed late is
late for the readers only: the stored row, the answer to GitHub and its 10 seconds do not depend on it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.pulls import handoff
from agent_hub.stream.publish import hint
from agent_hub.webhooks import deliveries, store

LOG = logging.getLogger("agent_hub.webhooks")
HINT = "github_events"
PASS_SECONDS = 1.0
PASS_LIMIT = 500
"""Deliveries one pass relays at most; GitHub sent up to 76,049 a day (about one a second) in the week of 2026-12-15."""
HINT_EVERY = 50
"""Relayed feed rows after which the platform devices are hinted within a pass (and once at its end)."""


@dataclass(frozen=True)
class Step:
    """One relayed delivery: its stored `seq`, whether it reached the feed, and the reads the hand-off asked for."""

    seq: int
    fed: bool
    reads: list[handoff.Read] = field(default_factory=list)


def _payload(body: bytes) -> dict[str, Any] | None:
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def _hand_on(connection: Any, stored: store.Stored, now: datetime) -> tuple[bool, list[handoff.Read]]:
    """Feed and hand-off of one stored delivery (module docstring), in the caller's savepoint."""
    if stored.event not in deliveries.EVENTS:
        return False, []
    payload = _payload(stored.body)
    if payload is None:  # the request stored only a JSON object; a row of another writer is handed to nobody
        return False, []
    found = deliveries.extract(stored.event, payload)
    seq = store.record(connection, stored.delivery_id, stored.hook_id, found, stored.received_at)
    if seq is None:  # its delivery ID is in the feed already (stored there before this table existed)
        return False, []
    return True, handoff.hand_off_safely(connection, stored.event, payload, seq, now)


def relay_one(connection: Any, now: datetime) -> Step | None:
    """Hand on the next stored delivery in the caller's transaction; None when none waits or another relay runs."""
    if not store.relay_lock(connection):
        return None
    stored = store.next_raw(connection)
    if stored is None:
        return None
    fed, reads = False, list[handoff.Read]()
    try:
        with connection.transaction():
            fed, reads = _hand_on(connection, stored, now)
    except Exception as exc:  # whatever fails, the delivery stays stored and the relay goes on
        LOG.warning("webhooks.relay seq=%d event=%s failed (%s)", stored.seq, stored.event, type(exc).__name__)
        with connection.transaction():
            store.count(connection, store.HANDOFF_FAILED, stored.event, now)
        fed, reads = False, []
    store.advance(connection, stored.seq, now)
    return Step(stored.seq, fed, reads)


def _platform_devices(connection: Any) -> list[UUID]:
    rows = connection.execute("SELECT id FROM hub.device WHERE kind = 'platform' AND state = 'active'").fetchall()
    return [UUID(str(row[0])) for row in rows]


def _hint(context: Any) -> None:
    with transaction(context.pool) as connection:
        devices = _platform_devices(connection)
    for device in devices:
        hint(device, HINT)


def drain(context: Any, limit: int = PASS_LIMIT, clock: Callable[[], datetime] | None = None) -> int:
    """One pass of the relay (module docstring): the deliveries it handed on."""
    now_of = clock or context.clock
    relayed = unhinted = 0
    while relayed < limit:
        with transaction(context.pool) as connection:
            step = relay_one(connection, now_of())
        if step is None:
            break
        relayed += 1
        handoff.enqueue(step.reads)
        unhinted += step.fed
        if unhinted >= HINT_EVERY:
            _hint(context)
            unhinted = 0
    if unhinted:
        _hint(context)
    return relayed


def run_job(context: Any) -> None:
    """The job `webhooks.relay`: one pass."""
    drain(context)
