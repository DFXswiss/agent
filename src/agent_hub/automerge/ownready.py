"""The merge right after the hub's own Ready (ADR-3487): one step, with no read of GitHub between the two.

GitHub answers the hub's Ready with the head it marked and, in the same answer, whether it can merge that head now
(`prflow.live.Marked`). So the job that wrote the Ready (`prflow.ready`) knows everything a build would ask GitHub for
after a Ready, and `follow` takes the next step right there, with the hub's own rows alone:

1. `keep`: the row of the pull request leaves draft (`pulls.handoff.own_ready`) and the kept facts of the draft become
   the facts of the same head out of draft (`readied.readied`), in one transaction and for exactly the state they knew.
2. The pull request is decided at once (`hubdecide.decide_finished`), which hands a merge whose every condition holds to
   the merge executor and wakes it. No condition is left out: the decision is the one of every build, and the executor
   asks its own last checks right before the merge as always.

**When the facts stay** (`keep`). They decided the Ready a moment ago; these are the conditions under which nothing but
the draft may have changed since:

- the row is open at exactly the head GitHub answered, and the facts are of that head and base, of a draft, without a
  failure and at most `hubfacts.REBUILD_S` old;
- they knew the row's newest change. Where the delivery of the Ready was faster, they knew the one right before it, and
  the delivery changed nothing else (`pulls.told.Told.readied`);
- the draft alone changes them (`readied.carriable`): nobody holds it, every fact was read, the rows of its heavy runs
  are judged, no approval counts, no fork and no release;
- the ledger knows no lost delivery of a check they may miss (`mirrored.doubtful`), and the merge commit they were built
  with has no check, status or workflow run of its own (`mirrored.COMMIT`);
- GitHub's answer says that it can merge the head: `clean`, or `unstable` through the hub's own statuses and displays
  alone (`readied.OWN_OPEN`), as a build reads the same words (`hubfacts._mergeable`).

Any doubt writes nothing: the delivery of the Ready then begins the carry of `hubfacts._carry` or a whole build, as
before. The note of the process about the draft (`readied.DRAFTS`) is not needed: what it proves beside the draft - the
rules of the base, its tip - holds for these facts exactly as for those of a pull request that never was a draft, until
their next build. So a restart between the build and the Ready costs nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.automerge import hubdecide, hubfacts, mirrored, readied, release_hold, unchanged
from agent_hub.jobs import wake
from agent_hub.merging import requests
from agent_hub.pulls import handoff
from agent_hub.pulls.sync import lock_head
from agent_hub.pulls.told import TOLD

LOG = logging.getLogger("agent_hub.automerge")
UNREAD = (hubfacts.LIGHT_UNREAD, hubfacts.MIGRATIONS_UNREAD, hubfacts.MERGEABLE_UNREAD, hubfacts.CHANGES_UNREAD)
APART = (hubfacts.GITHUB_MERGE, hubfacts.FORK_APPROVAL, release_hold.KEY)
_LOCKED = (
    "SELECT p.draft, p.changed_at, r.org_id, r.github_id FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.state = 'open' AND p.head_sha = %(head)s"
    " AND r.full_name = %(name)s FOR UPDATE OF p"
)
_FACTS = (
    "SELECT f.facts, f.merge_sha, f.built_at, f.source_read_at FROM hub.core_pull_facts f"
    " JOIN hub.core_pull p ON p.repo_id = f.repo_id AND p.number = f.number"
    " WHERE f.repo_id = %(repo)s AND f.number = %(number)s AND f.head_sha = p.head_sha AND f.base_ref = p.base"
    " AND f.failure IS NULL AND f.built_at >= %(aged)s AND f.facts -> 'draft' = 'true'::jsonb FOR UPDATE OF f"
)
"""The kept facts of the draft, read under the row's lock (`_LOCKED`), so nothing changes between the two."""
_KEEP = (
    "UPDATE hub.core_pull_facts f SET facts = %(facts)s, source_read_at = GREATEST(f.source_read_at, p.changed_at)"
    " FROM hub.core_pull p WHERE f.repo_id = %(repo)s AND f.number = %(number)s"
    " AND p.repo_id = f.repo_id AND p.number = f.number"
)
"""Each of the three by the keys of its rows."""


def _mergeable(facts: Mapping[str, Any], state: str | None) -> bool:
    return state == "clean" or (state == "unstable" and facts.get(readied.OWN_OPEN) is True)


def _alone(connection: Any, github_id: int | None, full_name: str, merge: str | None) -> bool:
    """Whether the hub's rows hold nothing of the merge commit the facts were built with; of a repository whose ID at
    GitHub is not known they say nothing."""
    if github_id is None:
        return False
    if merge is None:
        return True
    return mirrored._commit(connection, github_id, full_name.partition("/")[0], merge) == mirrored.NEVER


def keep(
    connection: Any, key: tuple[UUID, int], full_name: str, head: str, state: str | None, *, now: datetime
) -> tuple[str | None, bool]:
    """Keep the facts of the draft `key` after the hub's Ready of `head`, which GitHub answered with its merge `state`
    (module docstring): why they were not kept, None when they were, and whether a live merge request waited for
    them."""
    repo, number = key
    if state is None:
        return "no_merge_state", False
    names = {"repo": repo, "number": number, "head": head, "name": full_name}
    lock_head(connection, repo, head)  # before the row, as every writer of both (`pulls.locks`)
    row = connection.execute(_LOCKED, names).fetchone()
    if row is None:
        return "another_head", False
    draft, changed_at, org_id, github_id = row
    found = connection.execute(_FACTS, {**names, "aged": now - timedelta(seconds=hubfacts.REBUILD_S)}).fetchone()
    if found is None:
        return "no_facts", False
    facts, merge, built_at, knew = dict(found[0]), found[1], found[2], found[3]
    # the times of the row before and after the Ready; the same one while only this job knows of it
    before, after = (changed_at, changed_at) if draft else TOLD.readied_of(key) or (None, None)
    if before is None or after != changed_at or knew < before:
        return "changed", False
    if not readied.carriable(facts, UNREAD, APART):
        return "not_the_draft_alone", False
    if not _mergeable(facts, state):
        return "not_mergeable", False
    if mirrored.doubtful(connection, repo, number, built_at) or not _alone(connection, github_id, full_name, merge):
        return "doubtful", False
    if draft and not handoff.own_ready(connection, repo, full_name, number, now):
        return "unlisted", False
    values = {"repo": repo, "number": number, "facts": Jsonb(readied.readied(facts, mergeable=True))}
    connection.execute(_KEEP, values)
    return None, requests.facts_kept(connection, org_id, full_name, number)


def follow(
    pool: Any, clock: Callable[[], datetime], key: tuple[UUID, int], full_name: str, head: str, state: str | None
) -> bool:
    """After the commit of the outcome of the hub's own Ready of `head` (module docstring). Whether the facts were kept
    and the pull request was decided on them; otherwise the delivery of the Ready goes on as before."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the hub's pool helper, as `hubfacts.build_due`

    with transaction(pool) as connection:
        why, waited = keep(connection, key, full_name, head, state, now=clock())
    if why is not None:
        LOG.info("automerge.own_ready %s#%d facts not kept reason=%s", full_name, key[1], why)
        return False
    # the memory of the draft's build is used up (`hubfacts._carry`)
    unchanged.UNCHANGED.keep(key, None)
    readied.DRAFTS.keep(key, None)
    hubfacts._decide_again(key)
    if waited:
        wake(requests.EXECUTE_JOB)
    handed = hubdecide.decide_finished(pool, clock, pulls=[key], patient=True)
    hubdecide.name_waits(pool, clock, [key], patient=True, passed=True)
    LOG.info("automerge.own_ready %s#%d facts kept handed=%s", full_name, key[1], handed)
    return True
