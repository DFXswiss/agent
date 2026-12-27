"""The job of placed work VMs (ML-18 of docs/platform/runner-host-inventory.md; ADR-027 section 4
`<area>/jobs.py:JOBS`): `workplace.switched_off`.

While the switch `work_vm_anywhere` is off (`agent_hub.features.WORK_VM_ANYWHERE`) the calls stream of a placed work VM
does not exist (`agent_hub.workplace.stream`), so no session reaches its VM on another device any more. Its placement
would stay `running` all the same, renewed by its target's reports, and hold RAM and disk there until the source
releases a VM it cannot use.

The job ends what the switch left behind, every `INTERVAL_SECONDS` in every hub process, and does nothing while the
switch is on (no statement):

- every running placement ends `cancelled` with the reason `switched_off`. The source's next poll of the closed ticket
  answers it (`store.closed_answer`), so the source ends its record of the VM; the target's orders no longer list it
  and its next report answers `cancelled`, so the target deletes the VM. A placement that ended before the job came
  to it (`lost`, `ended`, or `cancelled` for another reason) keeps its state and reason, and the poll answers those;
- a placement that has not started ends the same way only once its source fell silent: its ticket's time
  (`hub.work_start.expires_at`, which every poll of the open ticket sets anew) lapsed `SILENT` ago or longer. The
  ticket's grant goes back and the ticket stays open, as on the target's report of a source that is gone
  (`store.source_gone`). While its source polls, the placement is withdrawn on the path of today's answers instead
  (`store.withdraw`, `agent_hub.capacity.starts.dispatch`). A source that polls again after the job is judged anew on
  that path; a size its own class does not offer gets its final answer there from the ended placement, which stays as
  the evidence that the hub placed the ticket (`starts._unoffered_placed`).

The hub, not a device, ends them (rule E-76).

Each pass works in steps of at most `STEP` tickets, each step one transaction (`step`): it takes the tickets' rows
first and skips one another transaction holds (`FOR UPDATE SKIP LOCKED`), in the one lock order of the placements
(`agent_hub.workplace.store._locked`: the ticket, then its placement), so it never waits for a request and never
deadlocks with one; a skipped ticket is judged by a later pass. At most `PASS_STEPS` steps per pass. `TICKETS` reads the
live placements, for which two partial indexes serve (`work_placement_live` by ticket, `work_placement_target` by
target; the planner chooses), and their tickets by primary key; `END_PLACEMENTS` reads the placements of the step's
tickets, `GIVE_BACK` only those tickets by primary key. None scans the history of either table (ADR-1191 section 3: a
job holds no row a call needs longer than its short step).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.features import WORK_VM_ANYWHERE
from agent_hub.jobs import Job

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
REASON = "switched_off"

TICKETS = (
    "SELECT w.seq FROM hub.work_placement p JOIN hub.work_start w ON w.seq = p.work_start"
    " WHERE p.state IN ('placed', 'accepted', 'running') AND (p.state = 'running' OR w.expires_at <= %(silent)s)"
    " ORDER BY w.seq LIMIT %(step)s FOR UPDATE OF w SKIP LOCKED"
)
"""The tickets of one step, locked: those of the running placements and of the unstarted ones with a silent source."""
END_PLACEMENTS = (
    "UPDATE hub.work_placement SET state = 'cancelled', reason = %(reason)s, ended_at = %(now)s"
    " WHERE work_start = ANY(%(tickets)s::bigint[]) AND state IN ('placed', 'accepted', 'running')"
)
"""End the live placements of the locked tickets (at most one each, `work_placement_live`)."""
GIVE_BACK = (
    "UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %(now)s"
    " WHERE seq = ANY(%(tickets)s::bigint[]) AND closed_at IS NULL"
)
"""The grant of the locked tickets that are still open goes back; a running placement's ticket closed at its start."""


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


JOBS = (Job("workplace.switched_off", INTERVAL_SECONDS, switched_off),)
