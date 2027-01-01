"""Who can merge a held pull request outside the core repositories follows the settings of its links and the roles of
its persons (docs/platform/pull-request-records.md, "The hub acts outside the core repositories").

Who can merge has two parts. What the build or the refused write says stays as it was judged (`merge_by`, `refused_by`).
Whether a link is set `off` or the pull request is no admin's changes without either (`by_person`, migration
`20270101014500_pull_record_pull_by_person`): a setting of auto-merge (`agent_hub.automerge.store.set_link`) and another
admin (`agent_hub.orgs.append.append_batch`) write it again in their own transaction with `FOLLOW`. What else changes
it - a name of a link, a mark, a task that worked on the pull request, a merged link - is written at the start of the
next pass of the job `records.outside_merge`. Each caller announces the changed holds after its commit
(`agent_hub.records.outside_hold`).

The module stands apart from `outside_hold`, which the merging area's own modules import: it takes the `off` of a link
from `agent_hub.merging.requests`, and both writers above load it when they run.
"""

from __future__ import annotations

from typing import Any, LiteralString
from uuid import UUID

from agent_hub.automerge import admins, owners
from agent_hub.merging import requests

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
merges for another reason never changes, so it is not read. What is beyond `FOLLOW_ROWS` or held by another transaction
follows with the next pass."""


def follow(connection: Any, org: UUID | None) -> None:
    """Let who can merge the held pull requests of `org` follow its settings and roles in this transaction (`FOLLOW`);
    the caller announces it after its commit."""
    connection.execute(FOLLOW, {"org": org})
