"""The heads the platform's writes published in the core repositories, for the merge owner's exemption (ADR-695,
addendum of 2026-12-29; `agent_hub.automerge.owners.HEAD_OWN`, table `hub.core_head_write`, function
`hub.core_head_chain`).

The exemption holds only for a head whose content the hub can prove to be the merge owner's tasks' own work: every
commit reachable from the head and not contained in the repository's default branch was made by such a task. The
hub's own record of each push proves it, never the absence of a record of somebody else. A device ties every
succeeded push to its repository, branch, head and the head's boundary commits with the operation's `succeeded`
transition (`written`, `agent_runner.contexts.involvement.written`), and the hub keeps it here in the same transaction
as the operation's end (`published`):

- `{repo, branch, head_sha, before_sha, boundaries, base_sha}` of a push for a listed core repository of the
  operation's organization: a row with the boundaries (`agent_runner.github.push.boundaries`: walking all parents from
  the head down to the default branch as GitHub has it, the device passes over the task's own commits,
  `results.own_commits`, and names every commit where that stops, at most four);
- the same without `boundaries` (a device that cannot name them, a rebase, a creation of a branch): a row without
  proof;
- `{}` (the write named no listed core repository, or a rebase found the branch up to date), or no `written` at all (a
  runner from before this change): no row. A write into a fork names the fork, never the repository it belongs to (a
  rebase always rewrites a fork), so a branch of a fork that bears a branch's name of a core repository is no write
  there.

The branch counts characters in the model and in the table alike (`bodies.WrittenHead`), so every name the model takes
is kept and the row never fails the operation's end; the device cuts a longer name to 255 characters.

`hub.core_head_chain` proves a head when a row with boundaries names it and each boundary is itself proven, and answers
the tasks of all those rows. A commit of anybody else therefore stops the proof wherever it sits: pushed on top of the
owner's branch and built upon, brought by a branch created from another branch, or the second parent of a merge commit.
The heads the branch had in between play no part, so forcing a branch back or deleting and recreating it changes
nothing. A merge of the default branch by the owner's task keeps the proof (the base's commits are not walked).
A head that never got a row (a lost report, a runner from before this change, a push made directly on GitHub) stops the
proof only until the owner's task pushes again: its own commits are passed over then. A commit no task made stays a
boundary for good: a push or GitHub's "Update branch" merge made on GitHub, or the hub's write path for employees.
A row is decided at once: after the commit the hub has auto-merge decide the pull requests of its repository again
(`decide_again`, `hubdecide.again`), without a person or a device.

The boundaries are measured against the default branch as it was at the push, so the device also names the head of
the default branch its walk passed over (`base_sha`). The hub keeps the line of the default branch from GitHub's push
deliveries (`default_pushed`, table `hub.core_default_head`): a forced push, a deleted branch, a lost or late delivery
and the first push after the default branch changed begin a new line. `hub.core_head_chain` counts a row only while
its `base_sha` lies on the current line, so a rewind or a new default branch ends every proof measured against the old
one, also one whose report arrives after the rewrite (the row's time decides nothing), and the owner's task's next
push proves the head anew. A row without `base_sha` proves nothing.

A member's modified runner can name any branch or boundaries in `written`: the row stays under that member's task,
so naming the owner's branch only adds a write of somebody else there, which fails closed.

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
    " boundaries, base_sha, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (operation_id) DO NOTHING"
)
_DEFAULT_HEAD = (
    "INSERT INTO hub.core_default_head (id, org_id, repo_id, branch, sha, line, at)"
    " SELECT n.id, r.org_id, r.id, %(branch)s, %(after)s,"
    " CASE WHEN %(plain)s AND c.sha = %(before)s AND c.branch = %(branch)s THEN c.line ELSE n.id END, %(now)s"
    " FROM hub.core_repo r LEFT JOIN LATERAL (SELECT d.branch, d.sha, d.line FROM hub.core_default_head d"
    " WHERE d.repo_id = r.id ORDER BY d.id DESC LIMIT 1) c ON true"
    " CROSS JOIN LATERAL (SELECT nextval('hub.core_default_head_id_seq') AS id) n"
    " WHERE r.id = %(repo)s AND r.default_branch = %(branch)s"
    " AND (NOT %(plain)s OR c.branch IS DISTINCT FROM %(branch)s OR c.sha IS DISTINCT FROM %(after)s)"
)
"""One row per delivered push to the repository's default branch (`default_pushed`, hub migration
`20261229160000_core_default_head`): the head it left and its `line`, the ID of the row that began the run of pushes
that were not forced and each started where the one before ended (as `hub.core_branch.linear_since` keeps it by
time). Any other push - forced, a deleted branch, one after a lost delivery or out of order, the first one, the first
one after GitHub's default branch changed - begins a new line with its own ID. The order is the IDs, never a clock. A
second hook's copy of the newest push adds nothing; an ID the sequence gave a row that is not written is only a gap."""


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
    bounds = getattr(written, "boundaries", None) if kind == "github.push" else None
    base = getattr(written, "base_sha", None) if bounds is not None else None
    branch, head = written.branch, written.head_sha
    values = (operation, org, task, found[0], branch, head, head_before, created, bounds, base, at)
    stored = connection.execute(_HEAD, values)
    return found[0] if stored.rowcount > 0 else None


def default_pushed(
    connection: Connection,
    repo: UUID,
    branch: str,
    *,
    before: str | None,
    after: str | None,
    forced: object,
    now: datetime,
) -> None:
    """Keep a delivered push to a branch of the listed core repository `repo` when it is the repository's default
    branch (`_DEFAULT_HEAD`; `agent_hub.pulls.handoff`, in the delivery's transaction): the line of default branch
    heads a proof's `base_sha` must lie on (`hub.core_head_chain`). `plain` as `hub.core_branch.linear_since`: `forced`
    exactly false and a head left."""
    plain = forced is False and after is not None
    values = {"repo": repo, "branch": branch, "before": before, "after": after, "plain": plain, "now": now}
    connection.execute(_DEFAULT_HEAD, values)


def decide_again(repo: UUID) -> None:
    """After the commit of a new row: the pull requests of `repo` that waited for the proof of their head are decided
    again at once (`hubdecide.again`, memory only, no statement)."""
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - auto-merge imports the outbox's neighbours

    hubdecide.again(repo=repo)
