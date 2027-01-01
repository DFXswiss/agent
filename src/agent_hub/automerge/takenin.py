"""The hub's own merge of the base into a merge owner's pull request keeps the owner's exemption (ADR-695, addendum of
2026-12-31; ADR-1660 section 4, "The base is taken in").

The exemption holds only for a head whose content the hub can prove (`agent_hub.automerge.heads`), and GitHub's
`update-branch` commit is published by no session, so no device names its boundaries. The hub does it here: it keeps the
row of `hub.core_head_write` a push of the owner's task that merged the base would have left - the task of the head
before, that head as the one boundary, the merged commit of the base as `base_sha` -, and `hub.core_head_chain` proves
it like every other row. So nothing of the proof itself is new or weaker:

- the head before (the first parent) has to be proven itself, by the chain, at every decision;
- the second parent has to be on the default branch's present history, by GitHub's own answer the chain counts
  (`heads.pushed` asks for it with the next read).

**When** (`prove`): after the hub's pull reader kept the facts of a head and before the head is decided. The row is
written only if all of this holds; whatever does not read leaves the head unproven:

1. the kept state of the head (`basestate`): exactly two parents, the second one on the base (it is the merge base of
   the head and the tip), a signature GitHub verified, and the platform's own App as the author. Whether GitHub names
   the App as the author of an `update-branch` commit is not in its documentation; another author leaves it unproven;
2. a base merge the hub sent for exactly the first parent (`hub.base_take`, `sent`), whose call proved no other head
   yet: one call makes one commit, so its ID is the row's key (`_CANDIDATE`). A row without `sent_at` is an order whose
   call was never released for the send (`basetake.stopped`), so no head can come from it;
3. the newest row with boundaries of the first parent is a merge owner's task's; nobody else's pull request needs one;
4. the content is GitHub's automatic merge of the two parents and nothing else (`review_carry.automatic`). The parents,
   the signature and the author alone never prove it: a session's commit and a conflict resolved in GitHub's editor are
   signed as well and can hold anything.

A read that failed is tried again with the next build (`prove` answers False, so the build is not remembered); a head
that is not the hub's merge is remembered for the life of the process (`NOT_OURS`), so its reads are made once.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Any
from uuid import UUID

from agent_hub.automerge import basestate, heads
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError

LOG = logging.getLogger("agent_hub.automerge")
NOT_OURS_MAX = 512
NOT_OURS: OrderedDict[tuple[UUID, str], None] = OrderedDict()
"""The heads whose content did not prove to be the hub's merge, the newest `NOT_OURS_MAX`: a commit never changes."""
_CANDIDATE = (
    "SELECT t.id, w.task_id, p.head FROM hub.core_pull p"
    " JOIN hub.base_take t ON t.pull_id = p.id AND t.head_sha = %(parent)s AND t.state = 'sent'"
    " AND t.sent_at IS NOT NULL"
    " CROSS JOIN LATERAL (SELECT x.task_id FROM hub.core_head_write x WHERE x.repo_id = p.repo_id"
    " AND x.head_sha = %(parent)s AND x.boundaries IS NOT NULL ORDER BY x.at DESC, x.operation_id DESC LIMIT 1) w"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.head_sha = %(head)s"
    " AND EXISTS (SELECT 1 FROM hub.task tk JOIN hub.org_merge_owner mo ON mo.org_id = p.org_id"
    " AND mo.person_id = tk.owner_id AND mo.ended_at IS NULL WHERE tk.id = w.task_id)"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_head_write o WHERE o.repo_id = p.repo_id AND o.head_sha = %(head)s"
    " AND o.boundaries IS NOT NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_head_write o WHERE o.operation_id = t.id)"
    " ORDER BY t.taken_at DESC, t.id DESC LIMIT 1"
)
"""The call that made the head, where the head still needs its proof (module docstring, 2 and 3): the unique key of the
pull request, `base_take_once`, `core_head_write_head`, the task, the setting and the row's own key, at most one row."""
_PROVEN = (
    "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, before_sha, created,"
    " boundaries, base_sha, at) VALUES (%(id)s, %(org)s, %(task)s, %(repo)s, %(branch)s, %(head)s, %(parent)s, false,"
    " ARRAY[%(parent)s::text], %(base)s, %(now)s) ON CONFLICT (operation_id) DO NOTHING"
)


async def prove(context: Any, app: GitHubApp, org: UUID, pull: Any, built: Any) -> bool:
    """Keep the proof of the head of `built` (`hubfacts.Built`, None for a build that failed) where it is the hub's own
    merge of the base into a merge owner's pull request (module docstring); `pull` the reader's row of it
    (`hubfacts.Pull`). False only while a read of GitHub failed: the next build asks again."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the reader's pool helper
    from agent_hub.pulls import review_carry  # noqa: PLC0415 - it imports the records, which import auto-merge

    state = None if built is None else basestate.known(built.facts.get(basestate.KEY))
    if state is None or len(state.parents) != 2 or not state.verified or not state.by_app:
        return True
    parent, merged = state.parents
    head, known = built.head_sha, (pull.repo_id, built.head_sha)
    if merged != state.merge_base or known in NOT_OURS:
        return True
    keys = {"repo": pull.repo_id, "number": pull.number, "head": head, "parent": parent}
    with transaction(context.pool) as connection:
        found = connection.execute(_CANDIDATE, keys).fetchone()
    if found is None:
        return True
    ident, task, branch = found
    item = review_carry.Due(org, pull.repo_id, pull.full_name, pull.number, built.base_ref, head, 1, ident, parent)
    try:
        ours = await review_carry.automatic(app, item, review_carry.Merge(parent, merged, head))
    except GitHubAppError as error:
        LOG.warning("proof of a base merge not read: %s", error.code)
        return False
    if not ours:
        NOT_OURS[known] = None
        while len(NOT_OURS) > NOT_OURS_MAX:
            NOT_OURS.popitem(last=False)
        return True
    now = context.clock()
    with transaction(context.pool) as connection:
        row = {**keys, "id": ident, "org": org, "task": task, "branch": branch, "base": merged, "now": now}
        connection.execute(_PROVEN, row)
        heads.pushed(connection, pull.repo_id, base=merged, task=task, now=now)
    heads.decide_again(pull.repo_id)
    return True
