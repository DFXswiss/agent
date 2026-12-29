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
the default branch its walk passed over (`base_sha`). The hub keeps the line of the default branch (table
`hub.core_default_head`) by one rule: a line continues only with a delivered push that starts exactly at its kept head
while nothing puts the order in doubt (`default_pushed`); everything else ends it - a forced push, a deleted branch, a
delivery out of order, a delayed or repeated delivery of an older push, a delivery GitHub lists and the hub never
stored (`hub.gh_delivery_gap`), a default branch switched away and back - and a new line begins only from a head the
hub's background read confirmed after the newest row (`confirm_default`). `hub.core_head_chain` counts a row only
while its `base_sha` lies on the current line (`hub.core_default_line`), so a rewind or a new default branch ends every
proof measured against the old one, also one whose report arrives after the rewrite (the row's time decides nothing),
and the owner's task's next push proves the head anew. In doubt no proof counts: the pull request falls back to the
workgroup's rules. A row without `base_sha` proves nothing.

The doubt ends by itself: an ordinary push keeps the line at once; after a forced push or a delivery out of order the
read the push of a listed default branch queues (`agent_hub.pulls.handoff`, seconds later) finds the delivered head and
begins the line again; after a lost delivery and for a newly listed repository the next reads of the repository
(`reconcile_seconds`, at most two) do. The confirmation is never older than the doubt it settles: the read keeps the ID
of the newest row before it asks GitHub (`newest`), and confirms only while that row is still the newest under the
repository's lock (`_LOCK`), which every delivery holds until its transaction ends; a delivery that arrives later
continues the read's line only with a push GitHub made after the read began (`READ_MARGIN_S`).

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

from dataclasses import dataclass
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
_DEFAULT_BRANCH = "SELECT default_branch FROM hub.core_repo WHERE id = %s"
"""The branch the hub keeps as the repository's default one (the reader's `store.write_repo`), by the primary key."""
_LOCK = "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended('core_default_head:' || %s::text, 0))"
"""One writer of a repository's line at a time, until its transaction ends: the deliveries of one repository arrive in
parallel, and the read's confirmation must see every delivery the hub kept before it (`confirm_default`)."""
_NEWEST = "SELECT id, branch, sha, line, stamp FROM hub.core_default_head WHERE repo_id = %s ORDER BY id DESC LIMIT 1"
"""The repository's newest row, by the index `core_default_head_newest`."""
_DEFAULT_HEAD = (
    "INSERT INTO hub.core_default_head (id, org_id, repo_id, branch, sha, line, read, stamp, at)"
    " SELECT n.id, r.org_id, r.id, %(branch)s, %(sha)s, CASE WHEN %(begins)s THEN n.id ELSE %(line)s END,"
    " %(read)s, %(stamp)s, %(at)s FROM hub.core_repo r"
    " CROSS JOIN LATERAL (SELECT nextval('hub.core_default_head_id_seq') AS id) n WHERE r.id = %(repo)s"
)
"""A row of the line of the repository's default branch (hub migrations `20261229160000_core_default_head` and
`20261229214500_core_default_head_confirmed`): the head, its `line` (null: the doubt; its own ID: a read began
it), whether the hub's read wrote it, and the newest time of a push the line knows (`stamp`). The order is the IDs,
under `_LOCK`; an ID the sequence gave a row that is not written is only a gap."""
_LINE = "SELECT hub.core_default_line(%s)"
"""The current line of the repository (hub migration `20261229214500_core_default_head_confirmed`), null in doubt."""
READ_MARGIN_S = 10
"""How many seconds a read's time counts ahead of the hub's clock as the newest push time its line knows (`stamp`): a
push GitHub made before the read started cannot continue the line the read began, even with GitHub's clock a little
ahead of the hub's; an ordinary push within the margin only ends the line until the read its delivery queues."""


@dataclass(frozen=True)
class Newest:
    """The repository's newest row of `hub.core_default_head` (`_NEWEST`)."""

    id: int
    branch: str
    sha: str | None
    line: int | None
    stamp: int | None


def lock(connection: Connection, repo: UUID) -> None:
    """Take the lock of the repository's line until the transaction ends (`_LOCK`). The reader takes it first in the
    transaction that writes its read, before the rows of the repository and its branches, in the order the hand-off of
    a push takes them (the lock, then `hub.core_branch`), so neither waits for the other in a circle."""
    connection.execute(_LOCK, (repo,))


def newest(connection: Connection, repo: UUID) -> Newest | None:
    """The repository's newest row of the default branch's line; None without one. The reader keeps its ID before it
    asks GitHub (`confirm_default`, `mark`)."""
    found = connection.execute(_NEWEST, (repo,)).fetchone()
    return None if found is None else Newest(*found)


def _later(*stamps: int | None) -> int | None:
    kept = [stamp for stamp in stamps if stamp is not None]
    return max(kept) if kept else None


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
    pushed: int | None,
    now: datetime,
) -> None:
    """Keep a delivered push to a branch of the listed core repository `repo` when it is the repository's default
    branch (`_DEFAULT_HEAD`; `agent_hub.pulls.handoff`, in the delivery's transaction): the line of default branch
    heads a proof's `base_sha` must lie on (`hub.core_head_chain`). `pushed` is GitHub's time of the push
    (`repository.pushed_at`, epoch seconds), None when the delivery names none.

    The push continues the line only when it is plain (`forced` exactly false and a head left), starts exactly at the
    head of the newest row, that row lies on a line of the same branch, and `pushed` is not older than the newest push
    time the line knows (`stamp`). Every other push - forced, a deleted branch, one out of order, a delayed or repeated
    delivery of an older push, the first one after the default branch changed - adds a row in doubt (`line` null),
    which no proof counts and no delivery continues: only the hub's read begins a line again (`confirm_default`). A
    second hook's copy of the newest push adds nothing."""
    found = connection.execute(_DEFAULT_BRANCH, (repo,)).fetchone()
    if found is None or found[0] != branch:
        return
    connection.execute(_LOCK, (repo,))
    kept = newest(connection, repo)
    plain = forced is False and after is not None
    if plain and kept is not None and kept.branch == branch and kept.sha == after:
        return
    goes_on = (
        plain
        and kept is not None
        and kept.line is not None
        and kept.branch == branch
        and kept.sha == before
        and pushed is not None
        and (kept.stamp is None or pushed >= kept.stamp)
    )
    values = {
        "repo": repo,
        "branch": branch,
        "sha": after,
        "begins": False,
        "line": kept.line if goes_on and kept is not None else None,
        "read": False,
        "stamp": _later(kept.stamp if kept is not None else None, pushed),
        "at": now,
    }
    connection.execute(_DEFAULT_HEAD, values)


def confirm_default(
    connection: Connection,
    repo: UUID,
    *,
    branch: str | None,
    tip: str | None,
    mark: int | None,
    started: datetime,
) -> bool:
    """What the hub's background read of the repository found of its default branch (`agent_hub.pulls.reader`, in
    the transaction that writes the read): `branch` the default branch GitHub named, `tip` its head when it is a listed
    branch the read asked for (None: not asked), `mark` the ID of the repository's newest row before the read asked
    GitHub (`newest`), `started` the time before that.

    Nothing while the current line holds (`hub.core_default_line`). Otherwise, when no delivery came in after `mark`:
    a read that found the very head the newest row names on the same branch begins a line there (two observations
    agree, the read's one newer than every row); a read that found another head adds a row in doubt with it, which
    the next read confirms. The read's row takes `started` plus `READ_MARGIN_S` as the newest push time its line knows,
    so a delayed delivery of a push made before the read never continues it. A read that names another default branch
    than the newest row always ends the line: a branch switched away and back again is in doubt. True when the read
    began a line: the caller has auto-merge decide the repository's pull requests again after the commit
    (`decide_again`)."""
    if branch is None:
        return False
    connection.execute(_LOCK, (repo,))
    kept = newest(connection, repo)
    if kept is not None and kept.branch == branch:
        line = connection.execute(_LINE, (repo,)).fetchone()
        if line is not None and line[0] is not None:
            return False
    switched = kept is not None and kept.branch != branch
    if not switched and (tip is None or (kept.id if kept is not None else None) != mark):
        return False  # nothing asked, or a delivery came in while GitHub answered: the next read decides
    agree = not switched and kept is not None and kept.id == mark and kept.sha == tip and tip is not None
    values = {
        "repo": repo,
        "branch": branch,
        "sha": tip,
        "begins": agree,
        "line": None,
        "read": True,
        "stamp": _later(kept.stamp if kept is not None else None, int(started.timestamp()) + READ_MARGIN_S),
        "at": started,
    }
    connection.execute(_DEFAULT_HEAD, values)
    return agree


def decide_again(repo: UUID) -> None:
    """After the commit of a new row: the pull requests of `repo` that waited for the proof of their head are decided
    again at once (`hubdecide.again`, memory only, no statement)."""
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - auto-merge imports the outbox's neighbours

    hubdecide.again(repo=repo)
