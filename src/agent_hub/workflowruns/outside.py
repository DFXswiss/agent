"""The re-run of a workflow run in a repository the hub does not coordinate (`agent_hub.workflowruns`; ADR-3800, KONZEPT
E-102): one its organization's GitHub installation reaches, listed by nobody or listed without coordination.

- **Who**: an admin of the organization alone (`403 forbidden` `org_admin`). The write goes out with the App, so it must
  give nobody a right they lack at GitHub, and the hub knows no workgroup such a repository belongs to. The right is
  asked before the reach, so nobody else learns which repositories the installation reaches.
- **Where**: the repositories GitHub last named for the installation (`hub.installation_reach`), read from the database
  alone; any other is `404 not_found`. The job asks the scope in memory once more before it writes (`sender`).
- **What**: a re-run of any run of any branch, its failed jobs or every job. The hub holds no rule of such a repository:
  no reviewed list, no hard deny, no Review 1, no heavy slot. **GitHub judges the run**: one it does not know, that has
  not finished or that cannot run again ends `refused` with GitHub's status (`http_404`, `http_403`). A start is refused
  (`start_outside`), since the reviewed list alone names what the hub starts.
- **What is kept**: the workflow, branch, commit and attempt the mirror holds of the run, each NULL where it holds none.
  The mirror takes the deliveries of every repository the App's webhook names, also of these, so most runs are held. The
  hub reads nothing at GitHub for a request (KONZEPT E-93). The requests are kept in a table of their own
  (`hub.workflow_run_outside`): only who asked and the admins read them, and the hub code before ADR-3800, which shows
  every row of `hub.workflow_run_request` to every member, never names it.
- **The attempt it made** is never named: GitHub's answer to a re-run names none, and the mirror keeps no fact that says
  who asked for an attempt. Even the one right after the attempt it followed can be somebody else's, whose delivery came
  late. The list shows the run at its newest attempt.
- **The list** (`whole`): the mirror holds only what GitHub's deliveries named, so the list is current only while the
  ledger compared every webhook the hub expects a moment ago and knows of none of them that is missing.

A stored request is judged once more at its claim and right before the write (`judged`): the right and the reach
(`rights_lost`), and the attempt the mirror held when it was asked: `run_changed` once it holds a newer one, so a run
somebody re-ran meanwhile does not run twice. A repository the hub coordinates by then ends it `repository_kept`: its
rules hold there now, and the request was never judged by them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.ghmirror import losses
from agent_hub.orgs import rights

from . import target

Connection = psycopg.Connection[Any]
KEPT = "repository_kept"
"""The reason of a request whose repository the hub coordinates by now."""
REACHED = (
    "SELECT (SELECT m.id FROM hub.gh_repo m WHERE m.full_name = %(repo)s AND m.owner = %(owner)s AND NOT m.deleted"
    " ORDER BY m.as_of DESC LIMIT 1) FROM hub.installation_reach r"
    " WHERE r.org_id = %(org)s AND %(repo)s = ANY(r.repos)"
)
"""A row while the organization's installation reaches the repository, with GitHub's ID of it as the mirror names it, by
the primary key of the organization and the index `gh_repo_full_name`."""
RUN = (
    "SELECT w.attempt, w.workflow_file, w.head_branch, w.head_sha, w.head_repository_id FROM hub.gh_workflow_run w"
    " WHERE w.id = %(run)s AND w.owner = %(owner)s AND w.repository_id = %(github)s ORDER BY w.attempt DESC LIMIT 1"
)
"""The run as the mirror keeps it at its newest attempt, a range of the primary key."""
COMPARED_FOR = timedelta(seconds=90)
"""How long ago the last comparison with GitHub's list may be (`agent_hub.deliveryledger.ledger.COMPARED_SECONDS`)."""
EVER = datetime.min.replace(tzinfo=UTC)
"""A time before every delivery."""
WHOLE = (
    "SELECT COALESCE((SELECT bool_and(COALESCE(h.unlisted_until < %(since)s, true) AND COALESCE("
    "h.compared_at >= %(compared)s OR (h.error = 'hook_missing' AND h.error_at >= %(compared)s), false))"
    " AND bool_or(COALESCE(h.compared_at >= %(compared)s, false))"
    " FROM unnest(%(hooks)s::text[]) AS e (hook) LEFT JOIN hub.gh_hook_health h ON h.hook = e.hook), false)"
    " AND COALESCE("
    + losses.newest("%(github)s", "'workflow_run'")
    + " < %(since)s, true)"
)
"""Whether every webhook the hub expects was compared with GitHub's list a moment ago and none has missed a run's
delivery of the repository since a time: no gap (`ghmirror.losses.newest`, four entries of the index
`gh_delivery_gap_lost`) and no time GitHub no longer listed. Each expected webhook is looked up by the primary key, so
one that was never compared, or not for a day, counts as not compared. An App of which GitHub said a moment ago that it
has no webhook (`hook_missing`) sends nothing and holds nothing up, but at least one webhook must be compared. A former
webhook the hub does not expect any more does not count."""
TABLE = "hub.workflow_run_outside"
COLUMNS = (
    "id, org_id, repo, 'rerun'::text, workflow, branch, NULL::integer, head_sha, false, run_id, run_attempt,"
    " failed_only, actor_id, agent_id, idempotency_key, state, reason, created_at, claimed_at, ended_at, NULL::bigint,"
    " NULL::uuid, NULL::text, true"
)
"""A row in the order and the types of `store.COLUMNS`: a re-run of no pull request, without the heavy slot and without
a lead."""
INSERT = (
    f"INSERT INTO {TABLE} (id, org_id, repo, workflow, branch, head_sha, run_id, run_attempt, failed_only, actor_id,"
    " agent_id, idempotency_key, state, created_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s)"
    f" RETURNING {COLUMNS}"
)
FILE_RE = re.compile(r"\.github/workflows/([A-Za-z0-9._-]{1,95}\.ya?ml)")
"""The path of a workflow file; a run GitHub makes itself (`dynamic/...`) has none."""


@dataclass(frozen=True)
class Outside:
    """A repository outside the list; `github_id` is None while the mirror holds no row of it."""

    name: str
    github_id: int | None

    @property
    def owner(self) -> str:
        return self.name.partition("/")[0]


@dataclass(frozen=True)
class Rerun:
    """The claimed re-run of a run outside the list, as the job sends it (`sender.Sender`)."""

    org: UUID
    repo: str
    run_id: int
    failed_only: bool
    attempt: int | None = None
    """The attempt it follows: the newest one the mirror holds; None while it holds none."""


def reached(connection: Connection, org: UUID, repo: str) -> Outside | None:
    """The repository `repo` (lower case) the organization's installation reaches, None for any other."""
    values = {"org": org, "repo": repo, "owner": repo.partition("/")[0]}
    row = connection.execute(REACHED, values).fetchone()
    return None if row is None else Outside(repo, row[0])


def repository(connection: Connection, user: UUID, org: UUID, repo: str) -> Outside:
    """The repository `user` may re-run runs of (module docstring); `403 forbidden` `org_admin`, or `404 not_found`."""
    if not rights.can(connection, user, rights.ORG_ADMIN, org_id=org):
        raise HubError("forbidden", detail={"reason": "org_admin"})
    found = reached(connection, org, repo)
    if found is None:
        raise HubError("not_found")
    return found


def kept_run(connection: Connection, found: Outside, run_id: int) -> tuple[Any, ...]:
    """The attempt, workflow file, branch and commit the mirror holds of the run, each None where it holds none; the
    branch only of the repository itself, never the name of a fork's."""
    values = {"run": run_id, "owner": found.owner, "github": found.github_id}
    row = connection.execute(RUN, values).fetchone()
    if row is None:
        return None, None, None, None
    attempt, path, branch, head, repository = row
    file = None if path is None else FILE_RE.fullmatch(path)
    return int(attempt), None if file is None else file[1], branch if repository == found.github_id else None, head


def judged(connection: Connection, row: tuple[Any, ...], *, attempt: int | None) -> Rerun | str:
    """The order of a stored request (`store.COLUMNS`) that still applies, else the reason it does not; `attempt` is the
    one it is known to follow, from the request or the claim."""
    org, repo, run_id, failed_only, user = row[1], row[2], row[9], row[11], row[12]
    if target.kept(connection, org, repo) is not None:
        return KEPT
    try:
        found = repository(connection, user, org, repo)
    except HubError:
        return "rights_lost"
    newest = kept_run(connection, found, run_id)[0]
    if attempt is not None and newest is not None and newest > attempt:
        return "run_changed"
    return Rerun(org, repo, int(run_id), bool(failed_only), newest if attempt is None else attempt)


def whole(
    connection: Connection, found: target.Mirrored, *, hooks: Iterable[str], since: datetime, now: datetime
) -> bool:
    """Whether the ledger names no delivery of a run of the repository that GitHub sent after `since` (`EVER`: ever) and
    the hub missed, by its last comparison of each of `hooks`, the webhooks the hub expects (`WHOLE`;
    `deliveryledger.ledger.expected_hooks`, none while the ledger is off: never whole).

    A delivery lost since that comparison shows in the next, about 30 seconds later. What the ledger cannot tell:

    - a delivery GitHub lists late: more than about a minute late the next sweep of the list finds it, up to about 5
      minutes later; more than 10 minutes late possibly none does;
    - one GitHub never lists, or lists in a form the hub does not read;
    - one lost between the last comparison of a webhook and its removal at GitHub;
    - what GitHub sent before the ledger began, or while the hub did not serve the owner."""
    values = {"github": found.github_id, "since": since, "compared": now - COMPARED_FOR, "hooks": sorted(hooks)}
    [(complete,)] = connection.execute(WHOLE, values).fetchall()
    return bool(complete)
