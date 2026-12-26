"""The deliveries GitHub lists and the hub never stored (`hub.gh_delivery_gap`, the ledger of ADR-2032 S1c), as the
readers of the mirror ask for them: a fact such a delivery may have changed is not answered from the mirror
(`agent_hub.ghmirror.sessionread`, `.sessionchecks`, `agent_hub.automerge.heldchecks`)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

NEWEST = (
    "(SELECT d.delivered_at FROM hub.gh_delivery_gap d WHERE d.event = {event}"
    " AND d.closed_by IS DISTINCT FROM 'stored' AND d.reason <> 'owner' ORDER BY d.delivered_at DESC LIMIT 1)"
)
"""When GitHub sent the newest delivery of an event that the hub never stored, one entry of the index
`gh_delivery_gap_lost`: a condition on the time let a generic plan read the whole table. One of an owner the hub does
not serve (`owner`) is none."""
LOST = (
    "SELECT EXISTS (SELECT 1 FROM unnest(%(events)s::text[]) e (event) WHERE "
    + NEWEST.format(event="e.event")
    + " >= %(since)s)"
)
"""Whether one of the events has such a delivery since a time."""
COMPARED = (
    "(SELECT min(h.compared_at) FROM hub.gh_hook_health h WHERE h.compared_at >"
    " (SELECT max(m.compared_at) - interval '1 day' FROM hub.gh_hook_health m))"
)
"""When every webhook the ledger compares was last compared with GitHub's list, NULL without one; a former hook, a day
behind the others, does not count. A delivery lost before then is in the ledger, one lost since may not be."""
CHECK_EVENTS = ("check_run", "status", "workflow_run")
"""The events a commit's checks come from."""


def lost(connection: Any, events: Sequence[str], since: datetime) -> bool:
    """Whether GitHub lists a delivery of `events` since `since` that the hub never stored."""
    found = connection.execute(LOST, {"events": list(events), "since": since}).fetchone()
    return bool(found[0])
