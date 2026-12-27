"""Whether a user may start or re-run a workflow on a branch now (`agent_hub.workflowruns`): `check` is the one place
that judges a target, for the request (`store.create`) and again right before the write (`jobs`).

- The repository is a core repository the hub keeps for the organization, listed and coordinated (`REPOSITORY`).
- `develop`, `staging` and `main` (`catalog.LEADS`) are decided before any pull request, so a release pull request's
  head `staging` is the branch. They need an admin of the organization: a run there takes the one heavy slot everybody
  waits for, and no workgroup owns the branch.
- Every other branch is the head branch of exactly one open pull request of the repository itself, never of a fork
  (`fork_head`; `head_unknown` while the mirror does not hold which repository the head lies in). It needs an admin of
  the organization, or write rights in a workgroup of a task the pull request is linked to, as `pr ci-start` and the
  merge requests need them.
- On a pull request every workflow needs the clean Review 1 of the current head (`review1_missing`), from the source the
  switch `records_decide` names, as `agent_hub.cistart` judges it: GitHub runs the workflow file of the branch, which
  the branch may have changed, so none runs with the repository's secrets before a review of that head read it.

Whether another orchestrator of the user leads the pull request is judged before the request, for every guarded write
alike (`agent_hub.orchestration.gate`); `pulls_of` names it the pull request a request acts on.
Everything is read from the hub's own tables; a fact it does not hold refuses.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.pulls import review_source

from . import catalog

Connection = psycopg.Connection[Any]
PULLS_MAX = 10
"""The open pull requests of one head branch read at most; more than one of the repository itself is refused."""
WORKGROUPS_MAX = 20
"""The workgroups of the pull request's tasks asked for write rights at most, the newest link first."""
REPOSITORY = (
    "SELECT id, github_id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL"
    " AND coordinated"
)
BRANCH = "SELECT head_sha FROM hub.core_branch WHERE repo_id = %s AND name = %s AND unlisted_at IS NULL"
PULLS = {
    records: "SELECT p.number, p.head_sha, p.base, g.head_repository_id, p.review1_result = 'no_defect' AND "
    + review_source.held(1, records)
    + " FROM hub.core_pull p LEFT JOIN hub.gh_pull g ON g.repository_id = %(github)s AND g.number = p.number"
    " AND g.owner = %(owner)s WHERE p.repo_id = %(repo)s AND p.state = 'open' AND p.head = %(branch)s"
    " ORDER BY p.number LIMIT %(limit)s"
    for records in (False, True)
}
"""The open pull requests of a head branch, with the repository their head lies in as the mirror holds it (NULL: not
held) and whether the head has a clean Review 1 of the source `records_decide` names (`review_source.held`)."""
RUN_BRANCH = (
    "SELECT head_branch FROM hub.gh_workflow_run WHERE id = %s AND owner = %s AND repository_id = %s"
    " AND head_repository_id = %s ORDER BY attempt DESC LIMIT 1"
)
"""The branch of the repository itself a kept run tested."""
WORKGROUPS = (
    "SELECT t.wg_id FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id WHERE ct.repo_id = %s"
    " AND ct.number = %s GROUP BY t.wg_id ORDER BY max(ct.at) DESC, t.wg_id LIMIT %s"
)
"""The workgroups of the tasks a pull request is linked to."""


class Refused(Exception):
    """The target allows it not now, for `reason` (`409 conflict`), with the run or the request that is in the way."""

    def __init__(self, reason: str, **found: Any) -> None:
        super().__init__(reason)
        self.reason = reason
        self.found = found


@dataclass(frozen=True)
class Repository:
    """A core repository the hub keeps; `owner` is the GitHub owner its mirror rows are bound to."""

    id: UUID
    name: str
    github_id: int | None

    @property
    def owner(self) -> str:
        return self.name.partition("/")[0]


@dataclass(frozen=True)
class Target:
    """What a permitted start or re-run acts on, at the head the hub keeps now."""

    repository: Repository
    branch: str
    head_sha: str
    number: int | None = None
    base: str | None = None


def kept(connection: Connection, org: UUID, repo: str) -> Repository | None:
    """The core repository `repo` (lower case) the hub keeps for the organization, None for any other."""
    row = connection.execute(REPOSITORY, (org, repo)).fetchone()
    return None if row is None else Repository(UUID(str(row[0])), repo, row[1])


def repository(connection: Connection, org: UUID, repo: str) -> Repository:
    """The core repository `repo` (lower case) of the organization; `404 not_found` for any other."""
    found = kept(connection, org, repo)
    if found is None:
        raise HubError("not_found")
    return found


def _lead(connection: Connection, user: UUID, org: UUID, found: Repository, branch: str) -> Target:
    if not rights.can(connection, user, rights.ORG_ADMIN, org_id=org):
        raise HubError("forbidden", detail={"reason": "org_admin"})
    row = connection.execute(BRANCH, (found.id, branch)).fetchone()
    if row is None or row[0] is None:
        raise Refused("branch_unknown")
    return Target(found, branch, str(row[0]))


def _writes(connection: Connection, user: UUID, org: UUID, found: Repository, number: int) -> bool:
    """Whether the user is an admin of the organization or writes a workgroup of a task of the pull request."""
    if rights.can(connection, user, rights.ORG_ADMIN, org_id=org):
        return True
    rows = connection.execute(WORKGROUPS, (found.id, number, WORKGROUPS_MAX)).fetchall()
    return any(rights.can(connection, user, rights.WG_WRITE, wg_id=row[0]) for row in rows)


def _open(connection: Connection, found: Repository, branch: str, *, records: bool) -> tuple[list[Any], bool]:
    """The open pull requests of `branch` not known to lie in a fork, and whether one of a fork was left out."""
    values = {
        "repo": found.id,
        "github": found.github_id,
        "owner": found.owner,
        "branch": branch,
        "limit": PULLS_MAX,
    }
    rows = connection.execute(PULLS[records], values).fetchall()
    own = [row for row in rows if row[3] is None or row[3] == found.github_id]
    return own, len(own) < len(rows)


def pulls_of(connection: Connection, org: UUID, repo: str, *, branch: str | None, run_id: int | None) -> list[int]:
    """The open pull requests a start on `branch` or a re-run of `run_id` acts on: none for develop, staging and main,
    and none for what `check` or the re-run refuses anyway (an unkept repository or run, a fork)."""
    found = kept(connection, org, repo)
    if found is None:
        return []
    if run_id is not None:
        row = connection.execute(RUN_BRANCH, (run_id, found.owner, found.github_id, found.github_id)).fetchone()
        branch = None if row is None else row[0]
    if branch is None or catalog.place_of(branch) != catalog.PULL:
        return []
    return [int(row[0]) for row in _open(connection, found, branch, records=False)[0]]


def _pull(connection: Connection, user: UUID, org: UUID, found: Repository, branch: str, *, records: bool) -> Target:
    own, fork = _open(connection, found, branch, records=records)
    if not own:
        raise Refused("fork_head" if fork else "no_open_pull")
    if len(own) > 1:
        raise Refused("several_pulls")
    number, head, base, head_repository, reviewed = own[0]
    if not _writes(connection, user, org, found, int(number)):
        raise HubError("forbidden", detail={"reason": "wg_write"})
    if head_repository is None:
        raise Refused("head_unknown")
    if not reviewed:
        raise Refused("review1_missing")
    return Target(found, branch, str(head), int(number), str(base))


def check(
    connection: Connection,
    user: UUID,
    org: UUID,
    found: Repository,
    branch: str,
    *,
    workflow: catalog.Workflow | None,
    action: str,
    records: bool,
) -> Target:
    """The target of `action` with `workflow` on `branch` for `user` (module docstring): `Refused` with its reason, or
    `403 forbidden` with the right that is missing (`org_admin`, `wg_write`)."""
    place = catalog.place_of(branch)
    if workflow is None or not workflow.allows(action, place):
        raise Refused("not_permitted")
    if place != catalog.PULL:
        return _lead(connection, user, org, found, branch)
    return _pull(connection, user, org, found, branch, records=records)
