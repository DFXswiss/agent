"""The heads the platform's writes published in the core repositories, for the merge owner's exemption (ADR-695,
addendum of 2026-12-29; `agent_hub.automerge.owners.HEAD_OWN`, table `hub.core_head_write`).

The exemption holds only for a head the hub can prove to come from the merge owner's own task: the hub's own record of
the write, never the absence of a record of somebody else. A device ties every succeeded push and rebase to its
repository, branch and head with the operation's `succeeded` transition (`written`), and the hub keeps it here in the
same transaction as the operation's end (`published`):

- `{repo, branch, head_sha}` for a listed core repository of the operation's organization: a row with the
  repository's ID, the branch and the head;
- `{}` (the write named no listed core repository, or a rebase found the branch up to date), or no `written` at all (a
  runner from before this change, or one that has no list of the hub yet): no row. The head such a write published
  has no proof, so no merge owner's exemption holds for it, and the pull request keeps the rules of everybody else
  until a write of the owner's task that the hub keeps publishes its next head.

A write that never reports `succeeded` (an offline device, a stalled outbox, an operation that ended `failed` or
`expired` after its push reached GitHub) leaves no row either: the head it published is proven to be nobody's.
A row is decided at once: after the commit the hub has auto-merge decide the pull requests of its repository again
(`decide_again`, `hubdecide.again`), without a person or a device.

A repository the device names that is not such a repository of the organization (the hub unlisted it meanwhile) gets no
row: no merge owner's exemption is decided there. Only `github.push` and `github.rebase` move a branch of a session
(`WRITES`); a merge preparation, a commit and a creation move none (`agent_runner.github.commit`: no ref update).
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
    "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (operation_id) DO NOTHING"
)


def published(
    connection: Connection, *, operation: UUID, org: UUID, task: UUID, kind: str, written: Any, at: datetime
) -> UUID | None:
    """Keep what the `succeeded` transition of `operation` names of its head (module docstring): `written` its field,
    None when the device sent none. The repository of the row it wrote, so the caller has auto-merge decide its pull
    requests again after the commit (`decide_again`); None when it wrote none."""
    if kind not in WRITES:
        return None
    repo = getattr(written, "repo", None)
    if repo is None:
        return None  # no field, or `{}`: no listed core repository, or nothing moved
    found = connection.execute(_REPO, (org, str(repo).lower())).fetchone()
    if found is None:
        return None
    stored = connection.execute(_HEAD, (operation, org, task, found[0], written.branch, written.head_sha, at))
    return found[0] if stored.rowcount > 0 else None


def decide_again(repo: UUID) -> None:
    """After the commit of a new row: the pull requests of `repo` that waited for the proof of their head are decided
    again at once (`hubdecide.again`, memory only, no statement)."""
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - auto-merge imports the outbox's neighbours

    hubdecide.again(repo=repo)
