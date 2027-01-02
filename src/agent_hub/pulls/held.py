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
_KEPT: LiteralString = (
    "SELECT ty.repo_id, ty.number FROM hub.pr_link_auto_merge ty WHERE ty.wg_id = g.wg_id AND ty.epoch = g.epoch"
    " AND ty.tag = g.tag AND ty.repo_id IS NOT NULL"
)
"""The pull request the setting row of the link `g` keeps, by the primary key."""
TIE: LiteralString = (
    "("
    + _KEPT
    + ") UNION ALL (SELECT tz.repo_id, tz.number FROM ({{newest}}) tz WHERE NOT EXISTS ("
    + _KEPT
    + ")) UNION ALL (SELECT tw.repo_id, tw.number FROM hub.pr_link_watch tw WHERE tw.wg_id = g.wg_id"
    " AND tw.epoch = g.epoch AND tw.tag = g.tag AND EXISTS (SELECT 1 FROM hub.core_pull_task e"
    " WHERE e.repo_id = tw.repo_id AND e.number = tw.number AND e.task_id = g.task_id) AND NOT EXISTS ("
    + _KEPT
    + ") AND NOT EXISTS ({{newest}}))"
)
"""The pull request `(repo_id, number)` the hub's own records tie the link `g` to, no row without a tie: the one its
setting row keeps (`hub.pr_link_auto_merge.repo_id`, which follows every new task link of the link), else its newest
involvement row with a task link (`{newest}`: `agent_hub.merging.requests.NEWEST_ROW` of `g`, filled in by the user),
else the one its watch row names where `hub.core_pull_task` ties that to the link's task. `{newest}` looks at the newest
rows only, so without the kept one a link with many newer rows would lose its tie while its `off` still holds the pull
request (`merging.requests.off_at`), and a name could make it another one (Review 2 of #5367)."""
_TIES: LiteralString = (
    " FROM "
    + MEMBERS
    + " CROSS JOIN LATERAL ("
    + TIE
    + ") x(repo_id, number) LEFT JOIN hub.core_repo tr ON tr.id = x.repo_id"
)
"""The ties `(tr.org_id, tr.full_name, x.number)` of the links of a group, the `FROM` of a sub-select."""
TIED: LiteralString = (
    "(SELECT bool_and((tr.org_id, tr.full_name, x.number) IS NOT DISTINCT FROM ({pull}))" + _TIES + ")"
)
"""Whether every tie of a link of the group says the pull request `{pull}` (organization, repository, number); null
where none of its links is tied."""
TIES_OF: LiteralString = "(SELECT DISTINCT tr.org_id, tr.full_name, x.number" + _TIES + ")"
"""The pull requests `(org_id, full_name, number)` the ties of the links of the group say, each once; no row where none
of its links is tied. `TIED` of a pull request is null without a row here, true where every row is that pull request and
false else - for a statement that asks it of many names of one group and reads the group's ties once."""
TIED_APART: LiteralString = "(SELECT count(DISTINCT (tr.org_id, tr.full_name, x.number)) > 1" + _TIES + ")"
"""Whether the ties of the links of the group name more than one pull request."""
TIED_PULL: LiteralString = (
    "(SELECT min(tr.org_id::text)::uuid, min(tr.full_name), min(x.number)"
    + _TIES
    + " HAVING count(DISTINCT (tr.org_id, tr.full_name, x.number)) = 1 AND bool_and(tr.unlisted_at IS NOT NULL))"
)
"""The one pull request `(org_id, repo, number)` every tie of a link of the group says, in a repository the organization
took off its list; no row where none is tied, where they differ, or while the repository is listed."""
TIED_LINKS: LiteralString = (
    "(SELECT g.* FROM hub.core_repo kr CROSS JOIN LATERAL (SELECT ki.wg_id, ki.epoch, ki.tag FROM hub.core_pull_task kt"
    " JOIN hub.pr_involvement ki ON ki.id = kt.id WHERE kt.repo_id = kr.id AND kt.number = {pull}.number"
    " UNION SELECT kl.wg_id, kl.epoch, kl.tag FROM hub.pr_link kl JOIN hub.pr_link_watch kw ON kw.wg_id = kl.wg_id"
    " AND kw.epoch = kl.epoch AND kw.tag = kl.tag AND kw.repo_id = kr.id AND kw.number = {pull}.number"
    " WHERE kl.task_id IN (SELECT kt.task_id FROM hub.core_pull_task kt WHERE kt.repo_id = kr.id"
    " AND kt.number = {pull}.number)) kk JOIN hub.pr_link g ON g.wg_id = kk.wg_id AND g.epoch = kk.epoch"
    " AND g.tag = kk.tag JOIN LATERAL ("
    + TIE
    + ") x(repo_id, number) ON x.repo_id = kr.id AND x.number = {pull}.number"
    " WHERE kr.org_id = {pull}.org_id AND kr.full_name = {pull}.repo AND kr.unlisted_at IS NOT NULL)"
)
"""The links tied (`TIE`) to the pull request `{pull}` (an alias with `org_id`, `repo` and `number`) of a repository the
organization took off its list: first those with an involvement row of it (`core_pull_task_pull`) and those of its tasks
whose watch row names it (`pr_link_task`), then only the ones whose tie says it now."""
