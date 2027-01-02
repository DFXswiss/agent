"""The figure of a late merge (ADR-695, addendum of 2027-01-02: the hub merges in the moment the last merge condition
of a pull request is met; a merge that comes later is a defect).

Measured for 738 merges of the hub from 2026-12-30 to 2027-01-02, none followed its last condition within 5 seconds;
the median was 123 seconds and 42 took more than ten minutes. Nothing showed it: every step on the way was a pass that
ran in time by its own measure. So the merge executor measures each merge of the hub's own orders when it ends
(`measure`, after the commit that ends the request `merged`, in the executor's job and never in a request):

- **The last condition** (`CONDITION`, one statement by keys): the later of the newest review record of exactly the
  merged head, by the time the hub stored its review row, and the newest check run or status of that head, by
  GitHub's time of its end or last change; the hub's own explanations (`agent/hub`, `agent/light-checks`) are no
  checks. A head without either is not measured.
- **The figure** (`agent_hub.automerge.metrics.LAG`): the seconds from that time to the end of the merge request, in a
  histogram of the hub's textfile, and a counter of the merges later than `metrics.LAG_BOUND_S`, each named in one
  error line `automerge.merge late` with its repository, number and seconds.

The figure counts from the facts of the head alone. What a person held back and let go later - a freeze, an `off`, a
merge order given after the reviews - is in it as well: the line names the pull request, and its audit rows say which
it was. Only the hub's own orders are measured (`requests.AUTOMATIC`); a person's merge has no condition of the hub's.
A failure of the measurement is logged and never reaches the merge.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, LiteralString

from agent_hub.automerge import metrics

LOG = logging.getLogger("agent_hub.automerge")

CONDITION: LiteralString = (
    "SELECT GREATEST("
    "(SELECT max(v.read_at) FROM hub.core_review v WHERE v.repo_id = r.id AND v.number = %(number)s"
    " AND v.head_sha = %(head)s AND v.record_id IS NOT NULL),"
    " (SELECT max(coalesce(c.completed_at, c.updated_at)) FROM hub.core_check c WHERE c.repo_id = r.id"
    " AND c.head_sha = %(head)s AND c.kind IN ('check_run', 'status')"
    " AND c.name NOT IN ('agent/hub', 'agent/light-checks')))"
    " FROM hub.core_repo r WHERE r.org_id = %(org)s AND lower(r.full_name) = lower(%(repo)s)"
    " AND r.unlisted_at IS NULL"
)
"""The time of the last merge condition of a head (module docstring): the repository among those of its organization
(`core_repo_org`, a few rows), the review rows of the pull request by one range of `core_review_number`, the checks of
the head by one range of their unique key."""


def condition(connection: Any, org: Any, repo: str, number: int, head: str) -> datetime | None:
    """When the last merge condition of `head` was met by the hub's rows (`CONDITION`); None without any."""
    row = connection.execute(CONDITION, {"org": org, "repo": repo, "number": number, "head": head}).fetchone()
    return None if row is None else row[0]


def measure(pool: Any, org: Any, repo: str, number: int, head: str, *, merged_at: datetime) -> float | None:
    """Count the merge of `head` that ended at `merged_at` (module docstring); the seconds since its last condition,
    None when there is none to count from or the measurement failed."""
    try:
        with pool.connection() as connection, connection.transaction():
            met = condition(connection, org, repo, number, head)
    except Exception:  # the merge is made; its figure is lost, nothing else
        LOG.exception("automerge.merge lag of %s#%d not measured", repo, number)
        return None
    if met is None:
        return None
    lag = max(0.0, (merged_at - met).total_seconds())
    if metrics.LAG.merged(lag):
        LOG.error(
            "automerge.merge late: %s#%d merged %.1f s after its last condition (bound %.0f s)",
            repo, number, lag, metrics.LAG_BOUND_S,
        )  # fmt: skip
    return lag
