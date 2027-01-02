"""The job `automerge.merge_after`: it stores by which level Review 2 follows the merge of the pull requests an event
concerns, at once (ADR-1153, amendment of 2026-12-30; KONZEPT E-101, E-105).

`agent_hub.automerge.asked` names the events and wakes the job after their commit. A pass takes one ask after the other,
goes through its pull requests in pages of `PAGE` by an index, each page read and stored in a transaction of its own
(`mergereleases.store`), and sends the frame `pulls` after these commits: to the organizations of which an answer
changed, and to the one a saved setting named in any case. So a page that reads again on the frame finds the new level.
It also names the pull requests to the job of the stored decisions, which keep the release they were taken with
(`agent_hub.evaluation.decide.again`): those whose answer changed, and every one of a release (`asked.RELEASED`). Where
the safety net stored a changed answer first, it names them itself (`agent_hub.coordinator.nextstore`). When the queue
ran over, the pass goes through the pull requests of every release the hub keeps where a release was asked for
(`asked.RELEASES`, `_releases`), through every open one and through every one that ended (`asked.ENDED`), so no release
loses its decision and no closed pull request its answer; the job of the decisions loses no name either, however many it
gets.

That pass reads every release ever given, also those taken back and those of pull requests that ended, and every pull
request the hub keeps. It is bounded all the same: only a click of an admin writes a release, one per pull request or
task, so there are as many as admins ever clicked; it runs after an overrun of the queue alone, outside every request,
the ended ones last; and each of its statements reads at most `PAGE` releases or pull requests, or the links of one
task.

The ended ones are by far the most, so each page of them is an ask of its own: its frames go out after its commit, and
the rest goes to the end of the queue. So whatever is asked for during that walk waits for one page of them at most, of
`PAGE` pull requests, and for what was asked for before it.

An ask that failed is kept at the end of the queue, and the pass ends; the next one begins with the next event or after
`INTERVAL_SECONDS`, the walk over the ended ones with the page that failed. Without an ask a pass runs no statement.
"""

from __future__ import annotations

from typing import Any, LiteralString
from uuid import UUID

from agent_hub.automerge import asked, mergereleases, owners
from agent_hub.db.pool import transaction
from agent_hub.evaluation import decide
from agent_hub.merging import basewait
from agent_hub.pulls import frames, overview

INTERVAL_SECONDS = 5.0
PAGE = 50
"""The pull requests of one page, as of the job `coordinator.next_steps` (`nextstore.PAGE`)."""
_REPOS: dict[object, LiteralString] = {
    asked.EVERY: "SELECT id FROM hub.core_repo ORDER BY id",
    asked.ORG: "SELECT id FROM hub.core_repo WHERE org_id = %s ORDER BY id",
}
"""The core repositories of an ask, also those no longer listed: their pull requests lost the answer."""
_OPEN: LiteralString = (
    "SELECT id, number FROM hub.core_pull WHERE repo_id = %(of)s AND state = 'open' AND number > %(after)s"
    " ORDER BY number LIMIT %(page)s"
)
"""One page of the open pull requests of a repository: a range of `core_pull_open_number`."""
_ENDED: LiteralString = (
    "SELECT id, id FROM hub.core_pull WHERE state <> 'open' AND id > %(after)s ORDER BY id LIMIT %(page)s"
)
"""One page of the pull requests that are not open, of every repository: a range of the primary key, of which only the
few open ones are passed over."""
_TASK: LiteralString = (
    "SELECT q.id, q.id FROM (SELECT DISTINCT p.id FROM hub.core_pull_task lt JOIN hub.core_pull p"
    " ON p.repo_id = lt.repo_id AND p.number = lt.number WHERE lt.task_id = %(of)s AND lt.source = 'operation'"
    " AND lt.pull_id IS NOT NULL AND lt.role IN " + owners.WRITES + " OFFSET 0) q WHERE q.id > %(after)s"
    " ORDER BY q.id LIMIT %(page)s"
)
"""One page of the pull requests a release of the task may hold for (`mergerules.TASK_RELEASE` judges each): a range of
`core_pull_task_task`, the links of this task alone. A link without GitHub's ID of the pull request never releases."""
Cursor = tuple[UUID | int, ...]
"""Where a page begins: after the row with these values, which are the columns of a row after its first one."""
_CURSOR = ("after", "then")
"""The parameters that take the values of a `Cursor`, in their order."""
NOWHERE = UUID(int=0)
_RELEASED_PULLS: LiteralString = (
    "SELECT p.id, m.repo_id, m.number FROM (SELECT repo_id, number FROM hub.core_pull_merge_release"
    " WHERE (repo_id, number) > (%(after)s::uuid, %(then)s::integer) ORDER BY repo_id, number LIMIT %(page)s) m"
    " LEFT JOIN hub.core_pull p ON p.repo_id = m.repo_id AND p.number = m.number ORDER BY m.repo_id, m.number"
)
"""One page of the pull requests with a release of their own, standing or taken back: a range of the primary key of the
releases. A release without a pull request the hub holds is a row with the ID null and counts for the page, so no page
reads more than `PAGE` releases."""
_RELEASED_TASKS: LiteralString = (
    "SELECT m.task_id, EXISTS (SELECT 1 FROM hub.core_pull_task lt WHERE lt.task_id = m.task_id) FROM"
    " hub.task_merge_release m WHERE m.task_id > %(after)s ORDER BY m.task_id LIMIT %(page)s"
)
"""One page of the tasks with a release, standing or taken back, and whether each has a link at all: a range of the
primary key and one probe of `core_pull_task_task` for each. The links themselves are read task by task (`_TASK`), so
no statement grows with the links of all tasks of a page."""
_ONE: dict[object, LiteralString] = {
    asked.PULL: "SELECT id, number FROM hub.core_pull WHERE repo_id = %s AND number = %s",
    asked.LINKED: "SELECT p.id, p.number FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id"
    " WHERE r.full_name = %s AND r.unlisted_at IS NULL AND r.coordinated AND p.number = %s",
    asked.MIRRORED: "SELECT p.id, p.number FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id"
    " WHERE r.github_id = %s AND r.unlisted_at IS NULL AND r.coordinated AND p.number = %s",
}
"""One pull request: the few core repositories, then its unique key. By a name or an ID of GitHub only one of a
coordinated repository, since no other takes a release (`mergereleases`); a repository that stops being one is asked for
as a whole (`asked.org`)."""
_NAMES: LiteralString = "SELECT repo_id, number FROM hub.core_pull WHERE id = ANY(%s::uuid[])"
"""The pull requests of a page as `decide.again` takes them, by the primary key."""


def _page(
    context: Any, statement: LiteralString, values: Any, *, released: bool = False
) -> tuple[list[Any], set[UUID]]:
    """The rows of `statement`, their answers stored in the same transaction, and the organizations of the changed.
    After the commit the changed ones, all of them for a release (`released`), are decided again (`decide.again`)."""
    with transaction(context.pool) as connection:
        connection.execute(overview.NO_JIT)
        rows = connection.execute(statement, values).fetchall()
        pulls = [row[0] for row in rows if row[0] is not None]
        changed = mergereleases.store(connection, pulls, context.clock()) if pulls else {}
        again = pulls if released else list(changed)
        named = connection.execute(_NAMES, (again,)).fetchall() if again else []
    for repo_id, number in named:
        decide.again(repo_id, number)
    return rows, set(changed.values())


def _pages(
    context: Any, statement: LiteralString, of: object, after: Cursor, changed: set[UUID], *, released: bool = False
) -> None:
    """Every page of `statement` for `of`, from its start `after` until a short one."""
    while True:
        values = {"of": of, "page": PAGE, **dict(zip(_CURSOR, after, strict=False))}
        rows, orgs = _page(context, statement, values, released=released)
        changed |= orgs
        if len(rows) < PAGE:
            return
        after = tuple(rows[-1][1:])


def _releases(context: Any, changed: set[UUID]) -> None:
    """Every pull request with a release of its own, then those of every task with one, task by task in pages."""
    _pages(context, _RELEASED_PULLS, None, (NOWHERE, 0), changed, released=True)
    after = NOWHERE
    while True:
        with transaction(context.pool) as connection:
            tasks = connection.execute(_RELEASED_TASKS, {"after": after, "page": PAGE}).fetchall()
        for task, linked in tasks:
            if linked:
                _pages(context, _TASK, task, (NOWHERE,), changed, released=True)
        if len(tasks) < PAGE:
            return
        after = tasks[-1][0]


def _ended(context: Any, after: object, changed: set[UUID]) -> asked.Key | None:
    """One page of the pull requests that ended, and the ask for the rest; None after the last one."""
    rows, orgs = _page(context, _ENDED, {"after": after, "page": PAGE})
    changed |= orgs
    return None if len(rows) < PAGE else (asked.ENDED, rows[-1][1])


def _keep(context: Any, key: asked.Key, changed: set[UUID]) -> asked.Key | None:
    """Store the answers of the pull requests of `key`; the organizations of the changed ones go to `changed`. Answers
    the ask for what it leaves to a later turn (`_ended`), else None. What the mirror stored may be the merge commit a
    merge request waits for, so the merge executor looks first (`agent_hub.merging.basewait`; memory only), also where
    too many asks became those for every release, which come before the one for every pull request."""
    kind, *of = key
    if kind in (asked.MIRRORED, asked.RELEASES, asked.EVERY):
        basewait.moved()
    if kind in _ONE:
        changed |= _page(context, _ONE[kind], of, released=kind in asked.RELEASED)[1]
    elif kind == asked.TASK:
        _pages(context, _TASK, of[0], (NOWHERE,), changed, released=True)
    elif kind == asked.RELEASES:
        _releases(context, changed)
    elif kind == asked.ENDED:
        return _ended(context, of[0] if of else NOWHERE, changed)
    elif kind == asked.REPO:
        _pages(context, _OPEN, of[0], (0,), changed)
    else:
        with transaction(context.pool) as connection:
            repos = [row[0] for row in connection.execute(_REPOS[kind], of).fetchall()]
        for repo in repos:
            _pages(context, _OPEN, repo, (0,), changed)
    return None


def run_job(context: Any) -> int:
    """One pass (module docstring): how many asks it settled, one of several turns with its last."""
    settled = 0
    while (found := asked.ASKED.take()) is not None:
        key, tell = found
        changed: set[UUID] = set()
        try:
            rest = _keep(context, key, changed)
            changed |= tell
        except Exception:
            asked.ASKED.ask(key, tell)
            raise
        finally:
            frames.send(changed)  # after the commits, also those before a page that failed
        if rest is None:
            settled += 1
        else:
            asked.ASKED.ask(rest)  # after everything asked for meanwhile
    return settled
