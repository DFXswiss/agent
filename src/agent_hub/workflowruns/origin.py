"""Whether a workflow run belongs to a branch or to a tag, proven by what the hub keeps of GitHub's deliveries
(ADR-3800; KONZEPT E-93: nothing is read at GitHub for it).

GitHub names a tag as the `head_branch` of a tag's run too, and no field of a run tells the two apart. `kind` answers
`BRANCH` or `TAG` only on a proof, else None, by the run's event:

- `pull_request` and its kin: the run is of a pull request, whose head is always a branch;
- an event whose run GitHub always gives the default branch (`ON_DEFAULT`): `BRANCH` when the mirror keeps the named
  branch as the repository's default one (`hub.gh_repo.default_ref`, `REPOSITORY`);
- `push`: the push that started the run. The mirror keeps when GitHub made the run and of which commit (`PUSH_RUN`); the
  stored pushes of the repository around that time (`PUSHES`, `BEFORE` and `AFTER`) name their ref in full. A push of
  `refs/tags/<name>` is `TAG`, whatever else was pushed; without one a push of `refs/heads/<name>` that left the
  branch at the run's commit is `BRANCH`;
- every other event (`workflow_dispatch`, `create`, `registry_package`, `merge_group`, ...): None. Such a run may be a
  tag's, and no delivery the App's webhook sends names its ref in full.

None as well while the hub does not keep the run or the push - older than the stored deliveries, never delivered, or
delivered again only later - and when more deliveries lie around that time than are looked through (`LOOK`, `MOST`) or
one of the pushes cannot be read. The rows are those of the GitHub owner the repository's name names.
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import Any

import psycopg

Connection = psycopg.Connection[Any]
BRANCH, TAG = "branch", "tag"
PUSH = "push"
PULL = "pull_request"
"""The event of a pull request and the beginning of its kin (`pull_request_target`, `pull_request_review`, ...)."""
ON_DEFAULT = frozenset(
    {
        "branch_protection_rule",
        "check_run",
        "check_suite",
        "delete",
        "discussion",
        "discussion_comment",
        "fork",
        "gollum",
        "image_version",
        "issue_comment",
        "issues",
        "label",
        "milestone",
        "page_build",
        "public",
        "repository_dispatch",
        "schedule",
        "status",
        "watch",
        "workflow_run",
    }
)
"""The events whose `GITHUB_REF` is the default branch in GitHub's "Events that trigger workflows"."""
REPOSITORY = (
    "SELECT m.id, m.default_ref FROM hub.gh_repo m WHERE m.full_name = %(repo)s AND m.owner = %(owner)s"
    " AND NOT m.deleted ORDER BY m.as_of DESC LIMIT 1"
)
"""The repository as the mirror keeps it, by the index `gh_repo_full_name`."""
PUSH_RUN = (
    "SELECT w.head_sha, w.created_at FROM hub.gh_workflow_run w WHERE w.id = %(run)s AND w.owner = %(owner)s"
    " AND w.repository_id = %(github)s AND w.head_repository_id = %(github)s AND w.event = 'push'"
    " AND w.head_branch = %(branch)s AND w.created_at IS NOT NULL ORDER BY w.attempt DESC LIMIT 1"
)
"""The commit of a push run and when GitHub made it (the same for every attempt), a range of the primary key; no row
when the mirror names another event, name or repository than the caller."""
BEFORE, AFTER = timedelta(minutes=10), timedelta(minutes=5)
"""How long before and after GitHub made the run its push may have reached the hub: both follow the push within
seconds, in either order."""
LOOK = 5000
"""The deliveries looked through at most: about 1,600 arrive in 15 minutes at the measured peak
(`agent_hub.workflowruns.target.LOOK`)."""
MOST = 200
"""The pushes of the repository read at most."""
HEAD = 2048
"""The bytes read of a push: GitHub writes `ref`, `before` and `after` first, and a ref has at most 255 bytes."""
PUSHES = (
    "WITH near AS MATERIALIZED (SELECT r.seq, r.event, r.owner, r.repository FROM hub.github_delivery_raw r"
    " WHERE r.received_at >= %(since)s AND r.received_at <= %(until)s LIMIT %(look)s),"
    " pushes AS (SELECT n.seq FROM near n WHERE n.event = 'push' AND n.owner = %(owner)s AND n.repository = %(repo)s"
    " LIMIT %(most)s)"
    " SELECT (SELECT count(*) FROM near) >= %(look)s, p.seq,"
    " (SELECT substring(r.body FROM 1 FOR %(head)s) FROM hub.github_delivery_raw r WHERE r.seq = p.seq)"
    " FROM (SELECT 1) o LEFT JOIN pushes p ON true"
)
"""The pushes of the repository around a time, as stored, each with the head of its body; and whether more deliveries
arrived then than are looked through. By the index of the arrival and the primary key."""
REF_RE = re.compile(rb'\s*\{\s*"ref"\s*:\s*("(?:[^"\\]|\\.)*")\s*,')
AT_RE = re.compile(rb'(?:\s*"before"\s*:\s*"[0-9a-f]*"\s*,)?\s*"after"\s*:\s*"([0-9a-f]{40}|[0-9a-f]{64})"')


def ref_of(head: bytes) -> tuple[str, str | None] | None:
    """The ref a push names and the commit it left it at (None: not told right behind it), from the head of its body;
    None when the ref cannot be read."""
    found = REF_RE.match(head)
    if found is None:
        return None
    try:
        ref = json.loads(found[1])
    except ValueError:
        return None
    at = AT_RE.match(head, found.end())
    return str(ref), None if at is None else at[1].decode("ascii")


def _pushed(connection: Connection, values: dict[str, Any], branch: str, commit: str) -> str | None:
    """What the pushes around the run say (module docstring)."""
    rows = connection.execute(PUSHES, {**values, "look": LOOK, "most": MOST + 1, "head": HEAD}).fetchall()
    if rows[0][0] or len(rows) > MOST:
        return None
    refs = [ref_of(bytes(row[2])) for row in rows if row[1] is not None]
    if any(found is not None and found[0] == f"refs/tags/{branch}" for found in refs):
        return TAG
    return BRANCH if None not in refs and (f"refs/heads/{branch}", commit) in refs else None


def kind(connection: Connection, *, repo: str, run_id: int, event: str, branch: str) -> str | None:
    """`BRANCH`, `TAG` or None for the run `run_id` of `repo`, which GitHub says `event` made on `branch` (module
    docstring)."""
    if event == PULL or event.startswith(f"{PULL}_"):
        return BRANCH
    if event != PUSH and event not in ON_DEFAULT:
        return None
    name = repo.lower()
    values: dict[str, Any] = {"repo": name, "owner": name.partition("/")[0]}
    found = connection.execute(REPOSITORY, values).fetchone()
    if found is None:
        return None
    if event != PUSH:
        return BRANCH if found[1] == branch else None
    run = connection.execute(PUSH_RUN, {**values, "github": found[0], "run": run_id, "branch": branch}).fetchone()
    if run is None:
        return None
    return _pushed(connection, {**values, "since": run[1] - BEFORE, "until": run[1] + AFTER}, branch, run[0])
