"""The heads the platform's writes published in the core repositories, for the merge owner's exemption (ADR-695,
addendum of 2026-12-29; `agent_hub.automerge.owners.HEAD_OWN`, table `hub.core_head_write`, function
`hub.core_head_chain`).

The exemption holds only for a head the hub can prove to come from the merge owner's own tasks, together with every
head its branch had since it was created: the hub's own record of each write, never the absence of a record of
somebody else. A device ties every succeeded write of a branch to its repository, branch, head and the head the branch
was at before with the operation's `succeeded` transition (`written`, `agent_runner.contexts.involvement.written`),
and the hub keeps it here in the same transaction as the operation's end (`published`):

- `{repo, branch, head_sha, before_sha}` for a listed core repository of the operation's organization: a row with the
  repository's ID, the branch, the head and the head before (`before_sha` null: the write created the branch, kept as
  `created`; the head itself: the branch was at the head already, so the write names no head before);
- the same without `before_sha` (a device that cannot name it): a row that names no head before, so the way back from
  every head on top of it breaks there (`hub.core_head_chain`);
- `{}` (the write named no listed core repository, or a rebase found the branch up to date), or no `written` at all (a
  runner from before this change): no row.

The way back from a head (`hub.core_head_chain`) follows `before_sha` to a row that created the branch. GitHub moves a
branch only from exactly the head the write read before (`github.push` a fast-forward from it, `github.rebase` with a
lease on it, `github.create_branch` only a branch that does not exist), so a head on that way is every head the branch
had since it was created, and a head that came another way breaks it: a push made directly on GitHub, the hub's own
write path for employees, a write of an older runner, or one that never reported `succeeded` (an offline device until
its report arrives, a stalled outbox, an operation that ended `failed` or `expired` after its push reached GitHub).
The head itself and every head on top of it then keep the rules of everybody else on that branch.
A row is decided at once: after the commit the hub has auto-merge decide the pull requests of its repository again
(`decide_again`, `hubdecide.again`), without a person or a device, so a report that arrives late closes the way back
and the pull request is decided with it.

The hub cannot compare `written` with the operation's own parameters: they reach it only sealed (ADR-003, ADR-014).
The device takes repository, branch and head from exactly those parameters and the executor's result in one function
(`agent_runner.contexts.involvement.written`), and the hub keeps a row only for a listed core repository of the
operation's own organization, under the operation's own task (both from the hub's row of the operation).

A repository the device names that is not such a repository of the organization (the hub unlisted it meanwhile) gets no
row: no merge owner's exemption is decided there. Only `github.push`, `github.rebase` and `github.create_branch` move a
branch of a session (`WRITES`); a merge preparation and a commit move none (`agent_runner.github.commit`: no ref
update), so the head they make reaches the hub with the push that publishes it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
WRITES = frozenset({"github.push", "github.rebase", "github.create_branch"})
"""The operation types that move a branch (`agent_runner.contexts.involvement.WRITTEN`)."""
_REPO = "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL"
"""The listed core repository of the name, by `core_repo_listed_name`: also one the hub reads only for the overview
(not `coordinated`), so a repository that is coordinated later still knows who wrote its branches
(`tests/platform/hub/pulls/test_coordinated_reads.py`, `READER`)."""
_HEAD = (
    "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, before_sha, created,"
    " at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (operation_id) DO NOTHING"
)


def before(written: Any) -> tuple[str | None, bool]:
    """The head before of `written` (module docstring) and whether the write created the branch: `before_sha` absent
    names no head before and created nothing."""
    fields: set[str] = getattr(written, "model_fields_set", set())
    if "before_sha" not in fields:
        return None, False
    found: str | None = written.before_sha
    return found, found is None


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
    head_before, created = before(written)
    values = (operation, org, task, found[0], written.branch, written.head_sha, head_before, created, at)
    stored = connection.execute(_HEAD, values)
    return found[0] if stored.rowcount > 0 else None


def decide_again(repo: UUID) -> None:
    """After the commit of a new row: the pull requests of `repo` that waited for the proof of their head are decided
    again at once (`hubdecide.again`, memory only, no statement)."""
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - auto-merge imports the outbox's neighbours

    hubdecide.again(repo=repo)
