"""The job `automerge.merge_after`: it stores by which level Review 2 follows the merge of the pull requests an event
concerns, at once (ADR-1153, amendment of 2026-12-30; KONZEPT E-101, E-105).

`agent_hub.automerge.asked` names the events and wakes the job after their commit. A pass takes one ask after the other,
goes through its pull requests in pages of `PAGE` by an index, each page read and stored in a transaction of its own
(`mergereleases.store`), and sends the frame `pulls` after these commits: to the organizations of which an answer
changed, and to the one a saved setting named in any case. So a page that reads again on the frame finds the new level.
It also names the pull requests to the job of the stored decisions, which keep the release they were taken with
(`agent_hub.evaluation.decide.again`): those whose answer changed, and every one of a release (`_RELEASED`).

An ask that failed is kept at the end of the queue, and the pass ends; the next one begins with the next event or after
`INTERVAL_SECONDS`. Without an ask a pass runs no statement.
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
_TASK: LiteralString = (
    "SELECT q.id, q.id FROM (SELECT DISTINCT p.id FROM hub.core_pull_task lt JOIN hub.core_pull p"
    " ON p.repo_id = lt.repo_id AND p.number = lt.number WHERE lt.task_id = %(of)s AND lt.source = 'operation'"
    " AND lt.role IN " + owners.WRITES + " OFFSET 0) q WHERE q.id > %(after)s ORDER BY q.id LIMIT %(page)s"
)
"""One page of the pull requests a release of the task holds for (`mergerules.TASK_RELEASE`): a range of
`core_pull_task_task`."""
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
_RELEASED = (asked.LINKED, asked.TASK)
"""The asks of a changed release: the save of a pull request's own stored its answer already, and the safety net may
have stored those of a task's, so the pass finds no change of them."""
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
        changed = mergereleases.store(connection, [row[0] for row in rows], context.clock()) if rows else {}
        again = [row[0] for row in rows] if released else list(changed)
        named = connection.execute(_NAMES, (again,)).fetchall() if again else []
    for repo_id, number in named:
        decide.again(repo_id, number)
    return rows, set(changed.values())


def _pages(
    context: Any, statement: LiteralString, of: object, after: object, changed: set[UUID], *, released: bool = False
) -> None:
    """Every page of `statement` for `of`, from its start `after` until a short one."""
    while True:
        rows, orgs = _page(context, statement, {"of": of, "after": after, "page": PAGE}, released=released)
        changed |= orgs
        if len(rows) < PAGE:
            return
        after = rows[-1][1]


def _keep(context: Any, key: asked.Key, changed: set[UUID]) -> None:
    """Store the answers of the pull requests of `key`; the organizations of the changed ones go to `changed`. What the
    mirror stored may be the merge commit a merge request waits for, so the merge executor looks first
    (`agent_hub.merging.basewait`; memory only), also where too many asks became one for every pull request."""
    kind, *of = key
    if kind in (asked.MIRRORED, asked.EVERY):
        basewait.moved()
    if kind in _ONE:
        changed |= _page(context, _ONE[kind], of, released=kind in _RELEASED)[1]
    elif kind == asked.TASK:
        _pages(context, _TASK, of[0], UUID(int=0), changed, released=True)
    elif kind == asked.REPO:
        _pages(context, _OPEN, of[0], 0, changed)
    else:
        with transaction(context.pool) as connection:
            repos = [row[0] for row in connection.execute(_REPOS[kind], of).fetchall()]
        for repo in repos:
            _pages(context, _OPEN, repo, 0, changed)


def run_job(context: Any) -> int:
    """One pass (module docstring): how many asks it settled."""
    settled = 0
    while (found := asked.ASKED.take()) is not None:
        key, tell = found
        changed: set[UUID] = set()
        try:
            _keep(context, key, changed)
            changed |= tell
        except Exception:
            asked.ASKED.ask(key, tell)
            raise
        finally:
            frames.send(changed)  # after the commits, also those before a page that failed
        settled += 1
    return settled
