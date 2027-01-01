"""The one rule of which named pull request the hub's reader holds current (ADR-1316 D-2), shared by the job
`agent_hub.pulls.linked`, which leaves exactly those to the reader, and the open list of `agent_hub.contexts.watch`,
which then shows no older failed read of the job as a cause; and the one rule of which pull request the hub's own
records tie the links of a group to (`TIED`), shared by all jobs that store an end on a watch row. A module of its own
without imports of the hub: `pulls.linked` imports `pulls.tasks`, which imports `contexts.watch`, so `watch` cannot
import `linked` when it loads."""

from __future__ import annotations

from typing import LiteralString

READER_HOLDS = (
    "EXISTS (SELECT 1 FROM hub.core_repo r JOIN hub.core_pull c ON c.repo_id = r.id AND c.number = p.number"
    " WHERE r.org_id = p.org_id AND r.full_name = p.repo AND r.unlisted_at IS NULL AND r.read_error IS NULL"
    " AND r.read_failure IS NULL AND r.reader = 'ok')"
)
"""The hub's reader holds the named pull request `p` (`hub.pr_link_pull`) current: a `hub.core_pull` row of its number
in a listed repository whose reader is `ok` without a read error or failure. Every listed repository counts, an
overview-only one (`coordinated` false) too: the reader keeps its pull requests as well (ADR-1516 section 2), so its
state is the reader's and the job does not read it."""
MEMBERS: LiteralString = (
    "(SELECT g.* FROM hub.pr_link g WHERE g.wg_id = {wg}"
    " AND (coalesce(g.same_epoch, g.epoch), coalesce(g.same_tag, g.tag)) = {root} OFFSET 0) g"
)
"""The links `g` of the pull request with the root `{root}` (`agent_hub.contexts.same.members`): one probe of the index
`pr_link_root`, which `OFFSET 0` keeps apart from what is joined to it."""
TIE: LiteralString = (
    "({{newest}}) UNION ALL (SELECT tw.repo_id, tw.number FROM hub.pr_link_watch tw WHERE tw.wg_id = g.wg_id"
    " AND tw.epoch = g.epoch AND tw.tag = g.tag AND EXISTS (SELECT 1 FROM hub.core_pull_task e"
    " WHERE e.repo_id = tw.repo_id AND e.number = tw.number AND e.task_id = g.task_id) AND NOT EXISTS ({{newest}}))"
)
"""The pull request `(repo_id, number)` the hub's own records tie the link `g` to, no row without a tie: its newest
involvement row with a task link (`{newest}`: `agent_hub.merging.requests.NEWEST_ROW` of `g`, filled in by the user),
else the one its watch row names where `hub.core_pull_task` ties that to the link's task - the tie of
`agent_hub.contexts.linkstates`."""
_TIES: LiteralString = (
    " FROM "
    + MEMBERS
    + " CROSS JOIN LATERAL ("
    + TIE
    + ") x(repo_id, number) LEFT JOIN hub.core_repo tr ON tr.id = x.repo_id)"
)
"""The ties `(tr.org_id, tr.full_name, x.number)` of the links of a group, the end of a sub-select."""
TIED: LiteralString = "(SELECT bool_and((tr.org_id, tr.full_name, x.number) IS NOT DISTINCT FROM ({pull}))" + _TIES
"""Whether every tie of a link of the group says the pull request `{pull}` (organization, repository, number); null
where none of its links is tied."""
TIED_APART: LiteralString = "(SELECT count(DISTINCT (tr.org_id, tr.full_name, x.number)) > 1" + _TIES
"""Whether the ties of the links of the group name more than one pull request."""
