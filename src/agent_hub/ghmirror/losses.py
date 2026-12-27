"""The deliveries GitHub lists and the hub never stored (`hub.gh_delivery_gap`, the ledger of ADR-2032 S1c), as the
readers of the mirror ask for them: a fact such a delivery may have changed is not answered from the mirror
(`agent_hub.ghmirror.sessionread`, `.sessionchecks`, `agent_hub.automerge.heldchecks`)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

_NEWEST = (
    "(SELECT d.delivered_at FROM hub.gh_delivery_gap d WHERE d.repository_id {repository} AND d.event {event}"
    " AND d.closed_by IS DISTINCT FROM 'stored' AND d.reason <> 'owner'"
    " ORDER BY d.repository_id DESC, d.event DESC, d.delivered_at DESC LIMIT 1)"
)


def newest(repository: str, event: str) -> str:
    """When GitHub sent the newest delivery of `event` of `repository` (each an SQL expression) that the hub never
    stored, NULL without one. One whose repository or event GitHub's list did not name counts for every one, and so does
    one from before the hub kept the repository; one of an owner the hub does not serve (`owner`) is none. Four entries
    of the index `gh_delivery_gap_lost`, by its whole order: a condition on the time let a generic plan read the whole
    table."""
    found = [
        _NEWEST.format(repository=of, event=named)
        for of in (f"= {repository}", "IS NULL")
        for named in (f"= {event}", "IS NULL")
    ]
    return f"GREATEST({', '.join(found)})"


LOST = (
    "SELECT EXISTS (SELECT 1 FROM unnest(%(events)s::text[]) e (event) WHERE "
    + newest("%(repository)s", "e.event")
    + " >= %(since)s)"
)
"""Whether a repository has such a delivery of one of the events since a time."""
COMPARED = (
    "(SELECT min(h.compared_at) FROM hub.gh_hook_health h WHERE h.compared_at >"
    " (SELECT max(m.compared_at) - interval '1 day' FROM hub.gh_hook_health m))"
)
"""When every webhook the ledger compares was last compared with GitHub's list, NULL without one; a former hook, a day
behind the others, does not count. A delivery lost before then is in the ledger, one lost since may not be."""
CHECK_EVENTS = ("check_run", "status", "workflow_run")
"""The events a commit's checks come from."""


def lost(connection: Any, repository: int, events: Sequence[str], since: datetime) -> bool:
    """Whether GitHub lists a delivery of `events` of the repository since `since` that the hub never stored."""
    values = {"repository": repository, "events": list(events), "since": since}
    found = connection.execute(LOST, values).fetchone()
    return bool(found[0])
