"""The heads the platform's writes published, for the merge owner's exemption (ADR-695, addendum of 2026-12-29;
`agent_hub.automerge.owners.HEAD_FREE`, table `hub.core_head_write`).

A device names the pull request of a push or rebase in its involvement row only once it found it: the pull request of
the same task at once, another task's only after `agent_runner.contexts.involvement.RESOLVE_WINDOW` (two days). Until
then the head a task of somebody else wrote would still count as the merge owner's. So the device ties the write to its
repository, branch and head when the operation succeeds, with its `succeeded` transition (`written`), and the hub keeps
it here in the same transaction as the operation's end (`published`):

- `{repo, branch, head_sha}` for a listed core repository of the operation's organization: a row with the
  repository's ID, the branch and the head;
- `{}` (the write named no listed core repository, or a rebase found the branch up to date): no row;
- no `written` at all (a runner from before this change, or one that has no list of the hub yet): an `open` row, since
  the hub cannot know which pull request the write changed. It ends with the operation's involvement row
  (`attributed`, called by `agent_hub.contexts.involvement.register`), which attributes the write as before; the
  route then has auto-merge decide the waiting pull requests again at once (`hubdecide.again`).

A repository the device names that is not such a repository of the organization (the hub unlisted it meanwhile) gets no
row: no merge owner's exemption is decided there. Only `github.push` and `github.rebase` move a branch (`WRITES`); a
merge preparation, a commit and a creation do not.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
WRITES = frozenset({"github.push", "github.rebase"})
"""The operation types that move a branch (`agent_runner.contexts.involvement.BRANCHED`)."""
_REPO = "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL"
"""The listed core repository of the name, by `core_repo_listed_name`: also one the hub reads only for the overview
(not `coordinated`), so a repository that is coordinated later still knows who wrote its branches
(`tests/platform/hub/pulls/test_coordinated_reads.py`, `READER`)."""
_HEAD = (
    "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, open, at)"
    " VALUES (%s, %s, %s, %s, %s, %s, false, %s) ON CONFLICT (operation_id) DO NOTHING"
)
_OPEN = (
    "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, open, at)"
    " VALUES (%s, %s, %s, true, %s) ON CONFLICT (operation_id) DO NOTHING"
)
_ATTRIBUTED = "DELETE FROM hub.core_head_write WHERE operation_id = %s AND open"
"""The open row of an operation, by its primary key (`attributed`)."""


def published(
    connection: Connection,
    *,
    operation: UUID,
    org: UUID,
    task: UUID,
    kind: str,
    written: Any,
    given: bool,
    at: datetime,
) -> None:
    """Keep what the `succeeded` transition of `operation` names of its head (module docstring): `written` its field,
    `given` whether the device sent the field at all. Nothing for a type that moves no branch."""
    if kind not in WRITES:
        return
    if not given:
        connection.execute(_OPEN, (operation, org, task, at))
        return
    repo = getattr(written, "repo", None)
    if repo is None:
        return  # `{}`: no listed core repository, or nothing moved
    found = connection.execute(_REPO, (org, str(repo).lower())).fetchone()
    if found is not None:
        connection.execute(_HEAD, (operation, org, task, found[0], written.branch, written.head_sha, at))


def attributed(connection: Connection, operation: UUID | str) -> bool:
    """The involvement row of `operation` attributes the write: its open row, if any, ends (module docstring). Whether
    one ended: then a pull request it held may pass now, and the caller has auto-merge decide again after its commit."""
    return connection.execute(_ATTRIBUTED, (operation,)).rowcount > 0
