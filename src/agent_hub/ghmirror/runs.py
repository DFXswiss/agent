"""The workflow runs of a commit of a pull request as the hub's own writes read them from the mirror (ADR-1661 step 5,
rules E-93 and E-94).

`pull_runs(connection, full_name, number, head_sha, now, enabled=...)` answers one `PullRuns`: the pull request as the
mirror keeps it - its state, head, base, head repository, creation, its newest reopening or change of base, and whether
another open pull request has the same head branch or is at the commit asked for, or one that ended since had the same
head branch and head - and every workflow run of `head_sha`
at its newest attempt, with where it comes from. `agent_hub.prflow.runs` decides on it which runs a cancellation, a
re-run or an approval names.

It reads the rows of the GitHub owner the repository's name names (the binding of `agent_hub.ghmirror.store`), in six
statements, each by a primary key or an index, and answers None unless they are current by the rules of
`agent_hub.ghmirror.ci`: the switches on, the whole stored range projected, no rebuild, no step of the projector between
the reads, no delivery waiting longer than `ci.LAG_SECONDS`, no open reason of the repository or the pull request and no
reason that names the commit, at most `ci.MAX_ROWS` runs. It is None as well while the mirror holds no row of the
repository or the pull request. None means: decide nothing now.

It does not ask for the commit's check runs or statuses as `ci.head_checks` does: a run GitHub holds has neither.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from agent_hub.ghmirror import ci

REPOSITORY = (
    "SELECT m.id, EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = 'repository' AND s.object_id = m.id"
    " AND (s.owner = m.owner OR s.owner IS NULL) AND s.closed_at IS NULL)"
    " FROM hub.gh_repo m WHERE m.full_name = %s AND m.owner = %s AND NOT m.deleted ORDER BY m.as_of DESC LIMIT 1"
)
"""The repository of a name for the owner the name names, by the index `gh_repo_full_name`, and whether an open reason
says its row is not current."""
PULL = (
    "SELECT p.state, p.head_ref, p.head_sha, p.head_repository_id, p.base_ref, p.base_sha, p.created_at,"
    " (SELECT max(e.at) FROM hub.gh_pull_event e WHERE e.pull_id = p.id AND e.owner = p.owner"
    "   AND (e.action = 'reopened' OR (e.action = 'edited' AND e.detail IS NOT NULL))),"
    " EXISTS (SELECT 1 FROM hub.gh_pull o WHERE o.head_sha = p.head_sha AND o.repository_id = p.repository_id"
    "   AND o.owner = p.owner AND o.id <> p.id AND o.state = 'open' AND o.head_ref = p.head_ref"
    "   AND o.head_repository_id IS NOT DISTINCT FROM p.head_repository_id),"
    " EXISTS (SELECT 1 FROM hub.gh_pull o WHERE o.head_sha = %s AND o.repository_id = p.repository_id"
    "   AND o.owner = p.owner AND o.id <> p.id AND o.state = 'open'),"
    " EXISTS (SELECT 1 FROM hub.gh_pull o WHERE o.head_sha = p.head_sha AND o.repository_id = p.repository_id"
    "   AND o.owner = p.owner AND o.id <> p.id AND o.state <> 'open' AND o.head_ref = p.head_ref"
    "   AND o.head_repository_id IS NOT DISTINCT FROM p.head_repository_id"
    "   AND (o.closed_at >= p.created_at) IS NOT FALSE),"
    " EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = 'pull' AND s.object_id = p.id AND s.owner = p.owner"
    "   AND s.closed_at IS NULL)"
    " FROM hub.gh_pull p WHERE p.repository_id = %s AND p.number = %s AND p.owner = %s"
)
"""The pull request by its repository and number; its newest reopening or change of base (an `edited` whose `detail`
names the previous base) by `gh_pull_event_once`; another open pull request of the same head branch by
`gh_pull_head_sha`: one branch has one head, so both rows name the same commit; another open pull request at the commit
asked for, of whatever branch, by the same index; and by it a pull request of the same head branch at the same commit
that ended after this one was made (an unknown time counts as one)."""
RUNS = (
    "SELECT DISTINCT ON (w.id) w.id, w.attempt, w.workflow_file, w.status, w.conclusion, w.linked_numbers,"
    " w.created_at, w.event, w.head_branch, w.head_repository_id, w.linked_head_sha, w.linked_base_sha"
    " FROM hub.gh_workflow_run w WHERE w.repository_id = %s AND w.head_sha = %s AND w.owner = %s"
    " ORDER BY w.id DESC, w.attempt DESC LIMIT %s"
)
"""The commit's workflow runs, each at its newest attempt, newest first, by `gh_workflow_run_head`."""
STATEMENTS = (REPOSITORY, PULL, RUNS)
"""Beside `ci.POSITION`, `ci.UNHELD` and `ci.AGAIN`; `tests/platform/hub/ghmirror/test_checks_timing.py` times each."""


class Run(NamedTuple):
    """A workflow run of the commit at its newest attempt; None where the mirror does not know it."""

    id: int
    attempt: int
    workflow_file: str | None
    status: str
    conclusion: str | None
    linked_numbers: tuple[int, ...]
    created_at: datetime | None
    event: str | None
    head_branch: str | None
    head_repository_id: int | None
    linked_head_sha: str | None
    linked_base_sha: str | None


class PullRuns(NamedTuple):
    """The pull request and the runs of the commit asked for (module docstring)."""

    repository_id: int
    state: str
    head_ref: str
    head_sha: str
    head_repository_id: int | None
    base_ref: str
    base_sha: str | None
    created_at: datetime | None
    changed_at: datetime | None
    """When it was last reopened or got another base; None: never."""
    shared: bool
    """Another open pull request has the same head branch."""
    beside: bool
    """Another open pull request, of whatever branch, is at the commit asked for."""
    past: bool
    """A pull request that ended since this one was made has the same head branch and head, whatever its base: a run of
    this one's time that names none may be the other's."""
    runs: tuple[Run, ...]


def _run(row: Sequence[Any]) -> Run:
    return Run._make((*row[:5], tuple(row[5]), *row[6:]))


def pull_runs(
    connection: Any, full_name: str, number: int, head_sha: str, now: datetime, *, enabled: bool
) -> PullRuns | None:
    """The pull request `number` of `full_name` and the runs of `head_sha`, None while they are not current (module
    docstring)."""
    if not enabled:
        return None
    name, sha = full_name.lower(), head_sha.lower()
    owner = name.split("/", 1)[0]
    rebuilding, since, waiting, rebuilds, seq = connection.execute(ci.POSITION).fetchone()  # seeded by the migration
    behind = waiting is not None and now - waiting > timedelta(seconds=ci.LAG_SECONDS)
    if rebuilding or since != 0 or behind:
        return None
    repository = connection.execute(REPOSITORY, (name, owner)).fetchone()
    if repository is None or repository[1]:
        return None
    pull = connection.execute(PULL, (sha, repository[0], number, owner)).fetchone()
    if pull is None or pull[11]:
        return None
    rows = connection.execute(RUNS, (repository[0], sha, owner, ci.MAX_ROWS + 1)).fetchall()
    unheld = connection.execute(ci.UNHELD, (repository[0], sha, owner)).fetchone()[0]
    if unheld or len(rows) > ci.MAX_ROWS or connection.execute(ci.AGAIN).fetchone() != (False, rebuilds, seq):
        return None
    return PullRuns._make((repository[0], *pull[:11], tuple(_run(row) for row in rows)))
