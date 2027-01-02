"""The end of an earlier pull request, as a webhook delivery of GitHub names it, for the pull requests outside the core
repositories that wait for it (docs/platform/pull-request-records.md, "The hub acts outside the core repositories").

The line `Merge order` of a text holds a pull request while an earlier one is open (`agent_hub.automerge.holds`).
Whether it is, the hub's read of GitHub says (`outside_read`): of the earlier one's own row, or, where the hub keeps
none, of the later one (`outside_order`). GitHub's `pull_request` delivery is what ends or begins that first (KONZEPT
E-105). So its hand-off (`agent_hub.pulls.handoff`) looks for these rows (`NAMED`, without a lock, in the transaction of
the feed) and, after its commit, hands them to the reader and begins its next pass at once (`tell`).
`outside_read.read_due` reads them before every other row, whenever their next read is due. The relay of the deliveries
waits for no row, and a delivery that comes while such a row is being read is answered by the pass after it. What a
stopped process did not read, the next read of the schedule makes up for.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.jobs import wake as wake_job
from agent_hub.records.outside_checks import Told

READ_JOB = "pulls.read"
"""The job of the reader (`agent_hub.pulls.jobs`), whose pass reads the rows told."""
ACTIONS = frozenset({"closed", "reopened"})
"""The actions of a `pull_request` delivery that end or begin a hold of the later ones."""
NAMED: LiteralString = (
    "SELECT id FROM hub.pull_record_pull WHERE org_id = ANY(%(orgs)s::uuid[]) AND repo = %(repo)s"
    " AND number = %(number)s AND state IS DISTINCT FROM 'merged'"
    " UNION SELECT id FROM hub.pull_record_pull WHERE org_id = ANY(%(orgs)s::uuid[])"
    " AND state IS DISTINCT FROM 'merged' AND state = 'open' AND (facts ->> 'after_unmerged') = 'true'"
    " AND (facts -> 'after_asked') ? %(name)s ORDER BY id"
)
"""The row of the pull request a delivery names, and the open ones whose last read asked GitHub for it and waits
(`holds.AFTER_ASKED`): one probe of `pull_record_pull_key` and one range of `pull_record_pull_due` per organization."""

TOLD: Told[UUID] = Told()
"""The rows of this process the reader still has to read."""


def named(connection: Any, orgs: Sequence[UUID], repo: str, number: int) -> list[UUID]:
    """The rows to read after the end or the reopening of `repo#number` (`NAMED`)."""
    if not orgs:
        return []
    params = {"orgs": list(orgs), "repo": repo, "number": number, "name": f"{repo}#{number}".lower()}
    return [row[0] for row in connection.execute(NAMED, params).fetchall()]


def tell(rows: Collection[UUID]) -> None:
    """Let the reader read `rows` now, after the commit of the delivery."""
    if rows:
        TOLD.add(rows)
        wake_job(READ_JOB)
