"""The holds of the pull requests outside the core repositories follow the settings of their links and the roles of
their persons (docs/platform/pull-request-records.md, "The hub acts outside the core repositories").

Who can merge has two parts. What the build or the refused write says stays as it was judged (`merge_by`, `refused_by`).
Whether a link is set `off` or the pull request is no admin's changes without either (`by_person`, migration
`20270101014500_pull_record_pull_by_person`): a setting of auto-merge (`agent_hub.automerge.store.set_link`) and another
admin (`agent_hub.orgs.append.append_batch`) write it again in their own transaction with `FOLLOW`, and announce the
changed holds after their commit (`agent_hub.records.outside_hold`). A setting that ends holds leaves `FOLLOW` to
`settle`, so that it stays within its maximum response time.

What else changes it, or ends the hold `held:opt_out` (`agent_hub.merging.requests.RELEASE`) - a name of a link, a mark,
a task that worked on the pull request, a merged or removed link - is written by `settle` right after: each of these
writers wakes the job `outside_hold.FOLLOW_JOB` after its commit (`outside_hold.wake`), so the open page shows it
within a second (KONZEPT E-105) and no request waits for it. `settle` goes on until nothing is left, one transaction of
at most `FOLLOW_ROWS` and `requests.RELEASE_ROWS` rows after the other, so what a setting or a role left beyond these
follows at once as well. Each pass of `records.outside_merge` begins with it too, for a wake a restart lost and for a
row another transaction held.

The module stands apart from `outside_hold`, which the merging area's own modules import: it takes the `off` of a link
from `agent_hub.merging.requests`, and both writers above load it when they run.
"""

from __future__ import annotations

from typing import Any, LiteralString
from uuid import UUID

from agent_hub.automerge import admins, owners
from agent_hub.merging import requests
from agent_hub.records import outside_hold

FOLLOW_ROWS = 50
"""The most rows one `FOLLOW` writes: it runs in a person's request under the global audit lock as well."""
FOLLOW: LiteralString = (
    requests.OFFS
    + ", other AS MATERIALIZED (SELECT p.id FROM hub.pull_record_pull p WHERE p.org_id = %(org)s AND p.hold IS NOT NULL"
    " AND (p.merge_by = 'hub' OR p.refused_by = 'hub')"
    f" AND p.by_person <> ({requests.OFF_AMONG} OR NOT ({admins.OUTSIDE} OR {owners.OUTSIDE}))"
    f" ORDER BY p.id LIMIT {FOLLOW_ROWS} FOR NO KEY UPDATE OF p SKIP LOCKED)"
    " UPDATE hub.pull_record_pull u SET by_person = NOT u.by_person FROM other WHERE u.id = other.id"
)
"""Write `by_person` of the organization's held rows again where a setting, a name or a role says something else now
(`requests.OUTSIDE_OFF`, `admins.OUTSIDE`, `owners.OUTSIDE`). One range of `pull_record_pull_hub_merges`: a row a person
merges for another reason never changes, so it is not read. A hidden hold follows once a write shows it again, which
wakes the job (`outside_hold.announced`). What is beyond `FOLLOW_ROWS` follows in the next transaction
of `settle`, what another transaction holds with its next pass."""


def follow(connection: Any, org: UUID | None) -> int:
    """Let who can merge the held pull requests of `org` follow its settings and roles in this transaction (`FOLLOW`);
    the number of rows changed. The caller announces it after its commit."""
    return int(connection.execute(FOLLOW, {"org": org}).rowcount)


def settle(pool: Any, org: UUID) -> int:
    """End the holds of `org` no `off` holds any more and let who can merge the others follow, each transaction
    announced after its commit, until one leaves nothing beyond its limits; the number of holds ended."""
    ended = 0
    while True:
        with outside_hold.announced(pool, follow=False) as connection:
            released = int(connection.execute(requests.RELEASE, {"org": org}).rowcount)
            followed = follow(connection, org)
        ended += released
        if released < requests.RELEASE_ROWS and followed < FOLLOW_ROWS:
            return ended
