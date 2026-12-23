"""Store first, use afterwards: the relay of the stored GitHub deliveries to the readers of today (ADR-1937 4.5).

`POST /v1/github/webhooks` only verifies, stores the delivery whole (`store.store_raw`) and answers; nothing that uses a
delivery runs in its request. The job `webhooks.relay` (`agent_hub.webhooks.jobs`) hands each stored delivery on after
that commit, in the order of arrival, from the relay's position (`hub.github_delivery_relay`):

- a delivery of `deliveries.EVENTS` goes into the feed of the platform devices (`store.record`, its routed fields sealed
  as ADR-798 A1.3a says, `received_at` the delivery's own time of arrival) and, when it is new there, to the hub's
  pull reader (`agent_hub.pulls.handoff.hand_off_safely`, with the feed's `seq` as before);
- a delivery that came through an `app` hook (the hook's kind, read with the row, `store.NEXT_RAW`) is fed like any
  other but never handed to the pull reader while `APP_HOOK_HANDOFF` is off (ADR-2032 S2, until S5): that is counted
  (`store.HANDOFF_SKIPPED`, reason `app_hook`) and the position moves on as for every delivery;
- every other event is stored and handed to no reader of today (ADR-1937 section 4.2; using it is step 2);
- after the commit the reads the hand-off asked for go into the reader's dirty queue (`handoff.enqueue`), its live
  frames are sent (a linked pull request whose cause of a failed read the delivery cleared, ADR-1316 D-2), and every
  active platform device gets the content-free hint `github_events` once per `HINT_EVERY` relayed feed rows and at the
  end of a pass.

One delivery is one transaction: the feed row, the hand-off and the move of the position commit together, so each
stored delivery is handed on exactly once. A relay holds the try lock `store.RELAY_LOCK` and never waits for another
one (no statement of it waits for a lock another relay holds). The pull reader's hand-off keeps its own savepoint
(`hand_off_safely`: a failure there is rolled back alone and counted `handoff_failed`, and the reader's reconciliation
covers it). Any other failure of a step - the feed row, a database or hub state such as the platform key, the
position - is logged (`webhooks.relay seq= failed`) and rolls the whole step back: the position stays, the pass ends
with the job's error, and the next pass hands that delivery on again. The feed has no reconciliation, so the relay
never skips a delivery; a failed reader never loses a stored one (ADR-1937 section 4.5), and a relay that stays stuck
shows as the job's errors and, for an owner with open pull requests, after 30 minutes as the alert
`agent-hub-github-hook-silent` (the feed's last delivery of its hook).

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
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import hint
from agent_hub.webhooks import deliveries, store

LOG = logging.getLogger("agent_hub.webhooks")
HINT = "github_events"
PASS_SECONDS = 1.0
PASS_LIMIT = 500
"""Deliveries one pass relays at most; GitHub sent up to 76,049 a day (about one a second) in the week of 2026-12-15."""
HINT_EVERY = 50
"""Relayed feed rows after which the platform devices are hinted within a pass (and once at its end)."""
APP_HOOK_HANDOFF = False
"""Whether a delivery that came through an `app` hook (ADR-1937 section 4.3, ADR-2032 S2) is handed to the pull reader.

Off until package S5 of ADR-2032: such a delivery is accepted for an installation a public organization of the platform
bound by its own unverified choice (`store.BOUND_LOCK`), and the pull reader writes what it is handed into the rows
of every organization whose list names the repository, which that organization's members read
(`agent_hub.pulls.handoff.listed_repos`). So the relay stores it, feeds it to the platform devices' sealed feed like
every delivery, counts the left-out hand-off (`store.HANDOFF_SKIPPED`, reason `app_hook`) and moves on; the deliveries
stay stored for the mirror's later projection and replay (S3). S5 lifts this - one change of this constant with its
tests - once `gh_installation` holds GitHub's own installation facts instead of the self-declared binding. The
deliveries of an `owner` hook are handed on as before."""


@dataclass(frozen=True)
class Step:
    """One relayed delivery: its stored `seq`, whether it reached the feed, and the reads the hand-off asked for."""

    seq: int
    fed: bool
    reads: list[handoff.Read] = field(default_factory=list)
    frames: Effects = field(default_factory=Effects)
    """The live frames the hand-off queued (a linked pull request's cleared cause), sent after the commit."""


def _payload(body: bytes) -> dict[str, Any] | None:
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def _hand_on(
    connection: Any, stored: store.Stored, now: datetime, frames: Effects | None = None
) -> tuple[bool, list[handoff.Read]]:
    """Feed and hand-off of one stored delivery (module docstring), in the caller's savepoint; `frames` takes the
    hand-off's live frames."""
    if stored.event not in deliveries.EVENTS:
        return False, []
    payload = _payload(stored.body)
    if payload is None:  # the request stored only a JSON object; a row of another writer is handed to nobody
        return False, []
    found = deliveries.extract(stored.event, payload)
    seq = store.record(connection, stored.delivery_id, stored.hook_id, found, stored.received_at)
    if seq is None:  # its delivery ID is in the feed already (stored there before this table existed)
        return False, []
    if stored.kind == store.APP and not APP_HOOK_HANDOFF:  # stored and fed, never read by the pull reader before S5
        store.count(connection, store.HANDOFF_SKIPPED, store.APP_HOOK, now)
        return True, []
    return True, handoff.hand_off_safely(connection, stored.event, payload, seq, now, effects=frames)


def relay_one(connection: Any, now: datetime) -> Step | None:
    """Hand on the next stored delivery in the caller's transaction; None when none waits or another relay runs."""
    if not store.relay_lock(connection):
        return None
    stored = store.next_raw(connection)
    if stored is None:
        return None
    frames = Effects()
    try:
        fed, reads = _hand_on(connection, stored, now, frames)
        store.advance(connection, stored.seq, now)
    except Exception as exc:  # the step rolls back whole: the position stays, the next pass hands it on again
        LOG.warning("webhooks.relay seq=%d event=%s failed (%s)", stored.seq, stored.event, type(exc).__name__)
        raise
    return Step(stored.seq, fed, reads, frames)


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
        step.frames.flush()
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
