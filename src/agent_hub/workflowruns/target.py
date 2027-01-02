"""Whether a user may start or re-run a workflow on a branch now (`agent_hub.workflowruns`): `check` is the one place
that judges a target, for the request (`store.create`), again for its claim and once more right before the write
(`jobs`).

- The repository is a core repository the hub keeps for the organization, listed and coordinated (`REPOSITORY`). A
  re-run in any other repository its installation reaches is `agent_hub.workflowruns.outside`.
- `develop`, `staging` and `main` (`catalog.LEADS`) are decided before any pull request, so a release pull request's
  head `staging` is the branch. They need an admin of the organization, because no workgroup owns the branch.
- Every other branch is the head branch of exactly one open pull request of the repository itself, never of a fork
  (`fork_head`; `head_unknown` while the mirror does not hold which repository the head lies in). It needs an admin of
  the organization, or write rights in a workgroup of a task the pull request is linked to, as `pr ci-start` and the
  merge requests need them.
- On a pull request every workflow needs the clean Review 1 of the current head (`review1_missing`), from the source the
  switch `records_decide` names, as `agent_hub.cistart` judges it: GitHub runs the workflow file of the branch, which
  the branch may have changed, so none runs with the repository's secrets before a review of that head read it.
- The review counts only for a head both witnesses of the hub name now (`Open.doubt`), the pull reader
  (`hub.core_pull`) and the mirror of GitHub's deliveries (`hub.gh_pull`): a pull request the mirror holds as ended is
  `no_open_pull`, one it holds at another head `not_the_head`, and while either witness is not current (`CURRENT`)
  `head_unknown`.
- A delivered push of the branch to any other commit moves the branch before either witness says so. It holds the branch
  as `head_unknown` from its arrival, projected or not, until a read of the pull reader that began more than `GRACE`
  after it still names the reviewed head (`_pushed`): GitHub may show an earlier read the old head. A push whose
  delivery reaches the hub only after the last read is not seen: the write names the branch, so GitHub then runs the new
  commit (ADR-1259).

Whether another orchestrator of the user leads the pull request is judged before the request, for every guarded write
alike (`agent_hub.orchestration.gate`); `pulls_of` names it the pull request a request acts on.
Everything is read from the hub's own tables; a fact it does not hold refuses.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NamedTuple, Protocol
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.ghmirror.ci import LAG_SECONDS
from agent_hub.ghmirror.projector import payload_of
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
AHEAD = 200
"""The stored deliveries the projector has not taken yet that are looked through for one of a pull request of the
repository; while that many wait, one of them counts as such."""
CURRENT = (
    "WITH mirror AS MATERIALIZED (SELECT q.replay_until IS NULL AND NOT q.clearing AND q.rebuild_requested_at IS NULL"
    " AND COALESCE((SELECT w.received_at FROM hub.github_delivery_raw w WHERE w.seq > q.seq ORDER BY w.seq LIMIT 1)"
    " >= %(late)s, true) AND (SELECT count(*) < %(ahead)s"
    " AND NOT COALESCE(bool_or(n.event = 'pull_request' AND n.repository = %(name)s), false)"
    " FROM (SELECT w.event, w.repository FROM hub.github_delivery_raw w WHERE w.seq > q.seq ORDER BY w.seq"
    " LIMIT %(ahead)s) n) AND NOT EXISTS (SELECT 1 FROM hub.gh_sync_reason m WHERE m.kind = 'repository'"
    " AND m.object_id = %(github)s AND (m.owner = %(owner)s OR m.owner IS NULL) AND m.closed_at IS NULL) AS current"
    " FROM hub.gh_position q WHERE q.name = 'projector') "
)
"""Whether the mirror's pull requests of the repository are current: no rebuild, no stored delivery waiting longer than
`ci.LAG_SECONDS` for the projector and none of a pull request of the repository waiting at all, and no open reason of
the repository - the rules `agent_hub.ghmirror.sessionread` answers a session's reads by."""
CONFIRMED = "GREATEST(CASE WHEN p.written_by <> 'delivery' THEN p.read_at END, r.reconciled_at)"
"""When the newest read of GitHub that names the row's head began: the reader's own read of the pull request, or its
comparison of the whole repository. A delivery is none: GitHub may send an older one after a push."""
PULLS = {
    records: CURRENT
    + "SELECT p.number, p.head_sha, p.base, g.head_repository_id, p.review1_result = 'no_defect' AND "
    + review_source.held(1, records)
    + ", g.state, g.head_sha, g.head_ref = p.head AND (SELECT mirror.current FROM mirror)"
    " AND NOT EXISTS (SELECT 1 FROM hub.gh_sync_reason m WHERE m.kind = 'pull' AND m.object_id = g.id"
    " AND m.owner = g.owner AND m.closed_at IS NULL) AND r.reader = 'ok' AND r.read_error IS NULL"
    f" AND {CONFIRMED} >= %(now)s::timestamptz - 2 * make_interval(secs => r.reconcile_seconds), {CONFIRMED}"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.gh_pull g ON g.repository_id = %(github)s AND g.number = p.number"
    " AND g.owner = %(owner)s WHERE p.repo_id = %(repo)s AND p.state = 'open' AND p.head = %(branch)s"
    " ORDER BY (g.head_repository_id <> %(github)s) IS TRUE, p.number LIMIT %(limit)s"
    for records in (False, True)
}
"""The open pull requests of a head branch as `Open`, one statement and so one state of both witnesses. The reader is
current while it reads the repository and read the pull request, or compared the whole repository with GitHub, within
its last two reconciliations: a delivery that was lost shows there. Those known to lie in a fork come last, so the limit
never cuts one of the repository itself for them."""
GRACE = timedelta(minutes=5)
"""How long after a push GitHub may still show a read the old head, as a release's canary allows for it
(`agent_hub.release.canary.IDLE_GRACE`). The push itself queues a read at once (`agent_hub.pulls.handoff`), so a read
that began earlier says nothing about the push."""
PUSHES = (
    "WITH late AS MATERIALIZED (SELECT w.seq, w.event, w.repository, w.size FROM hub.github_delivery_raw w"
    " WHERE w.received_at >= %(since)s ORDER BY w.received_at DESC LIMIT %(look)s),"
    " pushes AS (SELECT l.seq, sum(l.size) OVER () AS bytes FROM late l WHERE l.event = 'push'"
    " AND l.repository = %(name)s AND COALESCE((SELECT"
    r""" substring(encode(substring(w.body FROM 1 FOR 300), 'escape') FROM '^\{"ref" *: *"([A-Za-z0-9._/-]+)"')"""
    " FROM hub.github_delivery_raw w WHERE w.seq = l.seq), %(ref)s) = %(ref)s)"
    " SELECT (SELECT count(*) FROM late) >= %(look)s, p.seq, CASE WHEN p.bytes <= %(bytes)s THEN"
    " (SELECT w.body FROM hub.github_delivery_raw w WHERE w.seq = p.seq) END"
    " FROM (SELECT 1) o LEFT JOIN pushes p ON true"
)
"""The pushes of the repository that arrived since a time, as stored: whether more deliveries arrived than are looked
through, and each push that may be one of the ref, with its body, NULL when the bodies together are larger than
`PUSH_BYTES`. GitHub writes the ref first, so the head of a body tells a push of another ref and its body is not read;
one whose head does not tell a whole plain ref (300 bytes hold the longest branch of a request) is read."""
LOOK = 5000
"""The deliveries looked through at most. The time is at most two reconciliations (`PULLS`) and `GRACE` back, so 15
minutes, in which about 1,600 arrive at the measured peak (`agent_hub.ghmirror.projector.PASS_LIMIT`)."""
PUSH_BYTES = 2 * 1024 * 1024
"""The bodies of pushes read at most, so that the request stays within its maximum: those of the asked branch in these
15 minutes, so large pushes of other branches hold nothing. The 30 pushes a whole repository gets then at 120 an hour
(ADR-1137) may have 70 kB each."""
NUMBERS = (
    "SELECT p.number FROM hub.core_pull p LEFT JOIN hub.gh_pull g ON g.repository_id = %(github)s"
    " AND g.number = p.number AND g.owner = %(owner)s WHERE p.repo_id = %(repo)s AND p.state = 'open'"
    " AND p.head = %(branch)s AND (g.head_repository_id IS NULL OR g.head_repository_id = %(github)s)"
    " ORDER BY p.number LIMIT %(limit)s"
)
"""The open pull requests of a head branch not known to lie in a fork, whatever else holds for them."""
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


class Mirrored(Protocol):
    """A repository whose runs the mirror may keep: its name, GitHub's ID of it (None: unknown) and the GitHub owner its
    mirror rows are bound to."""

    @property
    def name(self) -> str: ...
    @property
    def github_id(self) -> int | None: ...
    @property
    def owner(self) -> str: ...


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


class Open(NamedTuple):
    """A row of `PULLS`: the pull request as the reader keeps it, with whether its head has a clean Review 1 of the
    source `records_decide` names (`review_source.held`), and as the mirror holds it (None: not held)."""

    number: int
    head_sha: str
    base: str
    head_repository: int | None
    reviewed: bool | None
    state: str | None
    mirrored_head: str | None
    current: bool | None
    confirmed: datetime | None

    def doubt(self) -> str | None:
        """Why no workflow runs on its branch now, None for a reviewed head both witnesses name; `_doubt` adds the
        pushes."""
        ordered = (
            ("head_unknown", self.head_repository is None or not self.current),
            ("no_open_pull", self.state != "open"),
            ("not_the_head", self.mirrored_head != self.head_sha),
            ("review1_missing", not self.reviewed),
        )
        return next((reason for reason, applies in ordered if applies), None)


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


def _lead(connection: Connection, user: UUID | None, org: UUID, found: Repository, branch: str) -> Target:
    if user is not None and not rights.can(connection, user, rights.ORG_ADMIN, org_id=org):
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


def _values(found: Repository, branch: str) -> dict[str, Any]:
    return {
        "repo": found.id,
        "github": found.github_id,
        "owner": found.owner,
        "name": found.name,
        "branch": branch,
        "limit": PULLS_MAX,
    }


def _open(
    connection: Connection, found: Repository, branch: str, *, records: bool, now: datetime
) -> tuple[list[Open], bool]:
    """The open pull requests of `branch` not known to lie in a fork, and whether one of a fork was left out."""
    values = {**_values(found, branch), "ahead": AHEAD, "now": now, "late": now - timedelta(seconds=LAG_SECONDS)}
    rows = [Open._make(row) for row in connection.execute(PULLS[records], values).fetchall()]
    own = [row for row in rows if row.head_repository is None or row.head_repository == found.github_id]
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
    return [int(row[0]) for row in connection.execute(NUMBERS, _values(found, branch)).fetchall()]


def _only(connection: Connection, found: Repository, branch: str, *, records: bool, now: datetime) -> Open:
    """The one open pull request of the repository itself whose head branch is `branch`."""
    own, fork = _open(connection, found, branch, records=records, now=now)
    if not own:
        raise Refused("fork_head" if fork else "no_open_pull")
    if len(own) > 1:
        raise Refused("several_pulls")
    return own[0]


def _pushed(connection: Connection, found: Repository, branch: str, pull: Open) -> bool:
    """Whether a push of `branch` to another commit than the head of `pull` arrived later than `GRACE` before the read
    that last confirmed that head, or may have: a push that cannot be read, or more than is looked through, counts as
    one. A push to the head itself after another one confirms nothing, since GitHub may deliver them out of order; a
    read after the grace does."""
    if pull.confirmed is None:
        return True
    own = f"refs/heads/{branch}"
    values = {"since": pull.confirmed - GRACE, "look": LOOK, "name": found.name, "ref": own, "bytes": PUSH_BYTES}
    for full, seq, body in connection.execute(PUSHES, values).fetchall():
        if full:
            return True
        if seq is None:
            continue
        payload = None if body is None else payload_of(bytes(body))
        ref = None if payload is None else payload.get("ref")
        if payload is None or not isinstance(ref, str):
            return True
        if ref == own and payload.get("after") != pull.head_sha:
            return True
    return False


def _doubt(connection: Connection, found: Repository, branch: str, pull: Open) -> str | None:
    """Why no workflow runs on `branch` now, by the pull request's rows and the pushes that arrived after them."""
    return pull.doubt() or ("head_unknown" if _pushed(connection, found, branch, pull) else None)


def _pull(
    connection: Connection, user: UUID, org: UUID, found: Repository, branch: str, *, records: bool, now: datetime
) -> Target:
    pull = _only(connection, found, branch, records=records, now=now)
    if not _writes(connection, user, org, found, pull.number):
        raise HubError("forbidden", detail={"reason": "wg_write"})
    doubt = _doubt(connection, found, branch, pull)
    if doubt is not None:
        raise Refused(doubt)
    return Target(found, branch, pull.head_sha, pull.number, pull.base)


def check(
    connection: Connection,
    user: UUID | None,
    org: UUID,
    found: Repository,
    branch: str,
    *,
    workflow: catalog.Workflow | None,
    action: str,
    records: bool,
    now: datetime,
) -> Target:
    """The target of `action` with `workflow` on `branch` for `user` (module docstring): `Refused` with its reason, or
    `403 forbidden` with the right that is missing (`org_admin`, `wg_write`). Without a `user` the hub itself asks, for
    a red branch (`store.request_red`): only the re-run of a light check on a branch without a pull request."""
    place = catalog.place_of(branch)
    if workflow is None or not workflow.allows(action, place):
        raise Refused("not_permitted")
    if user is None and (action != catalog.RERUN or workflow.kind != catalog.LIGHT):
        raise Refused("not_permitted")
    if place != catalog.PULL:
        return _lead(connection, user, org, found, branch)
    if user is None:
        raise Refused("not_permitted")
    return _pull(connection, user, org, found, branch, records=records, now=now)
