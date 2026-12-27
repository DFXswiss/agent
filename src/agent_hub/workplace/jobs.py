"""The jobs of placed work VMs (ML-18 of docs/platform/runner-host-inventory.md; ADR-027 section 4
`<area>/jobs.py:JOBS`): `workplace.switched_off` and `workplace.kept`.

**`workplace.switched_off`.** While the switch `work_vm_anywhere` is off (`agent_hub.features.WORK_VM_ANYWHERE`) the
calls stream of a placed work VM does not exist (`agent_hub.workplace.stream`), so no session reaches its VM on another
device any more. Its placement would stay `running` all the same, renewed by its target's reports, and hold RAM and disk
there until the source releases a VM it cannot use.

It ends what the switch left behind, every `INTERVAL_SECONDS` in every hub process, and does nothing while the
switch is on (no statement):

- every running placement, and every one whose disk is kept (stopped, or being resumed), ends `cancelled` with the
  reason `switched_off`. The source's next poll of the closed ticket answers it (`store.closed_answer`), so the source
  ends its record of the VM; the target's orders no longer list it and its next report answers `cancelled`, so the
  target deletes the VM and its disk. A placement that ended before the job came to it (`lost`, `ended`, or `cancelled`
  for another reason) keeps its state and reason, and the poll answers those;
- a placement whose VM never ran ends the same way only once its source fell silent: its ticket's time
  (`hub.work_start.expires_at`, which every poll of the open ticket sets anew) lapsed `SILENT` ago or longer. The
  ticket's grant goes back and the ticket stays open, as on the target's report of a source that is gone
  (`store.source_gone`). While its source polls, the placement is withdrawn on the path of today's answers instead
  (`store.withdraw`, `agent_hub.capacity.starts.dispatch`). A source that polls again after the job is judged anew on
  that path; a size its own class does not offer gets its final answer there from the ended placement, which stays as
  the evidence that the hub placed the ticket (`starts._unoffered_placed`).

**`workplace.kept`.** Every `INTERVAL_SECONDS` while the switch is on (while it is off the other job ends them all) it
ends the stopped placements whose disk is kept no longer (`store`, "A stopped VM keeps its disk"): its task closed, its
session ended (`store.SESSION_ENDED`), or `kept_until` passed - `cancelled` with that reason. No report comes for a
stopped VM, so nothing else would end it. A resume counts as stopped once its lease ran out a whole lease ago (a job is
no sign of a device, so it cannot ask `runplace.store.lapsed`): a target that is starting the disk is never cut off by
the time alone. Each target gets the hint `reconcile`; one that is offline deletes the disk when it comes back and its
orders no longer list the placement.

The hub, not a device, ends them (rule E-76).

Each pass works in steps of at most `STEP` tickets, each step one transaction (`step`): it takes the tickets' rows first
and skips one another transaction holds (`FOR UPDATE SKIP LOCKED`), in the one lock order of the placements
(`agent_hub.workplace.store._locked`: the ticket, then its placement), so it never waits for a request and never
deadlocks with one; a skipped ticket is judged by a later pass. At most `PASS_STEPS` steps per pass. `TICKETS` and
`KEPT` read the live and stopped placements, for which two partial indexes serve (`work_placement_live` by ticket,
`work_placement_target` by target; the planner chooses), and their tickets by primary key; `END_PLACEMENTS` reads the
placements of the step's tickets, `GIVE_BACK` only those tickets by primary key. None scans the history of either table
(ADR-1191 section 3: a job holds no row a call needs longer than its short step).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import WORK_VM_ANYWHERE
from agent_hub.jobs import Job
from agent_hub.stream.publish import hint
from agent_hub.workplace import store

LOG = logging.getLogger("agent_hub.workplace")
INTERVAL_SECONDS = 60.0
STEP = 100
"""The tickets of one step (one transaction)."""
PASS_STEPS = 20
"""The steps of one pass at most: 2,000 tickets, far more than the hub ever placed at once; the next pass takes the
rest."""
SILENT = timedelta(minutes=10)
"""How long the time of a ticket lapsed before its source counts as silent: longer than a restart of the hub, during
which no source can poll."""
REASON = store.SWITCHED_OFF

TICKETS = (
    "SELECT w.seq FROM hub.work_placement p JOIN hub.work_start w ON w.seq = p.work_start"
    " WHERE p.state IN ('placed', 'accepted', 'running', 'stopped')"
    " AND (p.state = 'running' OR p.kept_until IS NOT NULL OR w.expires_at <= %(silent)s)"
    " ORDER BY w.seq LIMIT %(step)s FOR UPDATE OF w SKIP LOCKED"
)
"""The tickets of one step, locked: those of the placements that run or whose disk is kept, and of the ones that never
ran with a silent source."""
END_PLACEMENTS = (
    "UPDATE hub.work_placement SET state = 'cancelled', reason = %(reason)s, ended_at = %(now)s"
    " WHERE work_start = ANY(%(tickets)s::bigint[]) AND state IN ('placed', 'accepted', 'running', 'stopped')"
)
"""End the live placements of the locked tickets (at most one each, `work_placement_live`)."""
GIVE_BACK = (
    "UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %(now)s"
    " WHERE seq = ANY(%(tickets)s::bigint[]) AND closed_at IS NULL"
)
"""The grant of the locked tickets that are still open goes back; a running placement's ticket closed at its start."""
KEPT = (
    "SELECT p.id, p.target, CASE WHEN t.state = 'closed' THEN 'task_closed'"
    " WHEN s.state = ANY(%(over)s) THEN 'session_ended' ELSE %(expired)s END"
    " FROM hub.work_placement p JOIN hub.work_start w ON w.seq = p.work_start"
    " JOIN hub.session s ON s.id = p.session_id JOIN hub.task t ON t.id = p.task_id"
    " WHERE p.state IN ('placed', 'accepted', 'stopped') AND p.kept_until IS NOT NULL"
    " AND (p.state = 'stopped' OR p.expires_at <= %(lapsed)s)"
    " AND (t.state = 'closed' OR s.state = ANY(%(over)s) OR p.kept_until <= %(now)s)"
    " ORDER BY w.seq LIMIT %(step)s FOR UPDATE OF w SKIP LOCKED"
)
"""The placements of one step whose disk is kept no longer, with their target and reason, their tickets locked."""
END_KEPT = (
    "UPDATE hub.work_placement p SET state = 'cancelled', reason = e.reason, ended_at = %(now)s"
    " FROM unnest(%(ids)s::uuid[], %(reasons)s::text[]) e (id, reason) WHERE p.id = e.id"
    " AND (p.state = 'stopped' OR p.state IN ('placed', 'accepted') AND p.expires_at <= %(lapsed)s)"
    " AND p.kept_until IS NOT NULL RETURNING p.target"
)
"""End them, unless a request changed one between the read and its lock (the state is asked again)."""


def step(connection: Any, now: datetime) -> tuple[int, int]:
    """One step (module docstring): the tickets taken and the placements ended."""
    tickets = [row[0] for row in connection.execute(TICKETS, {"silent": now - SILENT, "step": STEP}).fetchall()]
    if not tickets:
        return 0, 0
    values = {"tickets": tickets, "now": now, "reason": REASON}
    ended = connection.execute(END_PLACEMENTS, values).rowcount
    connection.execute(GIVE_BACK, values)
    return len(tickets), ended


def switched_off(context: Any) -> int:
    """One pass of `workplace.switched_off` (module docstring); the number of placements ended, logged when there were
    some. Nothing while the switch is on."""
    if context.config.features.enabled(WORK_VM_ANYWHERE):
        return 0
    ended = 0
    for _ in range(PASS_STEPS):
        with transaction(context.pool) as connection:
            taken, placements = step(connection, context.clock())
        ended += placements
        if taken < STEP:
            break
    if ended:
        LOG.info("workplace.switched_off placements_ended=%d", ended)
    return ended


def kept_step(connection: Any, now: datetime) -> tuple[int, list[UUID]]:
    """One step of `kept`: the placements taken and the targets of those it ended."""
    values = {
        "now": now,
        "lapsed": now - store.ATTEMPT_LEASE,
        "over": list(store.SESSION_ENDED),
        "expired": store.EXPIRED,
        "step": STEP,
    }
    due = connection.execute(KEPT, values).fetchall()
    if not due:
        return 0, []
    named = {"ids": [row[0] for row in due], "reasons": [row[2] for row in due]}
    ended = connection.execute(END_KEPT, {**named, "now": now, "lapsed": values["lapsed"]}).fetchall()
    return len(due), [UUID(str(row[0])) for row in ended]


def kept(context: Any) -> int:
    """One pass of `workplace.kept` (module docstring); the number of placements ended, logged when there were some.
    Nothing while the switch is off."""
    if not context.config.features.enabled(WORK_VM_ANYWHERE):
        return 0
    ended = 0
    for _ in range(PASS_STEPS):
        with transaction(context.pool) as connection:
            taken, targets = kept_step(connection, context.clock())
        ended += len(targets)
        for target in set(targets):
            hint(target, "reconcile")
        if taken < STEP:
            break
    if ended:
        LOG.info("workplace.kept placements_ended=%d", ended)
    return ended


JOBS = (
    Job("workplace.switched_off", INTERVAL_SECONDS, switched_off),
    Job("workplace.kept", INTERVAL_SECONDS, kept),
)
