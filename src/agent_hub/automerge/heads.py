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
`hub.core_default_head`) by one rule: **a head counts only when the hub's own read found it, or a later head of a
chain of plain pushes from it, on the default branch, and found the repository's newest row still the newest under the
repository's lock - at once when the read found exactly the head of that row and it is a waiting row of the line,
when it found exactly the newest head of a chain of plain pushes from a doubt's head only once it began at least
`STALE_S` seconds after that doubt, otherwise only when it began at least `STALE_S` seconds after the newest row; a
delivery alone never makes a head count, and any doubt about the order ends the line.**

- A delivered push (`default_pushed`) that is plain (`forced` exactly false, a head left), starts exactly at the head
  of the line's newest row of the default branch, and names a GitHub time of the push (`repository.pushed_at`) newer
  than the newest one the line knows (`stamp`, a tie is no newer) keeps the line: its head waits for a read (`read`
  false) and the heads counted so far stay valid. Every other delivery - forced, a deleted branch, one that starts
  elsewhere, one without a time or with an older one, the first one after the default branch changed - adds a row in
  doubt (`line` null), which ends the line; one known to be out of order (no time, or older than `stamp`) names no head
  (`sha` null), and is `clean` when it is a plain push after a row of the line or a clean doubt (a late or repeated
  older push, a second hook's late copy). A plain push from the line's newest head after clean doubts waits on the
  line again, without a read row (`checked` null), so nothing counts until a read finds it. A second hook's copy of
  the newest push adds nothing.
- After a doubt that names a head (a delivery's or a read's), a plain push from exactly that head with a newer time
  begins a chain (`line` the doubt's ID, neither `read` nor `clean`, `checked` null), and a plain push with a newer
  time from the chain's newest head adds to it; nothing counts on a chain (`hub.core_default_line` needs a read row).
  Nothing chains from a doubt without a head: the next delivery that names a head and continues no line is a doubt
  with a head, and a chain may begin there.
- A read (`confirm_default`) that found the newest row's head adds a read row (`checked` its own ID): the same line
  goes on after waiting heads or a gap, a new one begins after a doubt; one that found the head of the line's newest
  row after clean doubts lets the same line go on, its waiting heads counted; one that began `STALE_S` after a
  chain's doubt and found the chain's newest head counts the chain as a line (the doubt's head itself does not
  count); one that found another head adds a row in doubt with it, which ends the line and which the next such read
  confirms.
- `hub.core_head_chain` counts a row's `base_sha` only as a head of the current line up to its newest read row
  (`hub.core_default_line`: the newest row names a head and the default branch, its line's newest read row,
  `checked`, began a minute after every push delivery GitHub lists and the hub never stored, `hub.gh_delivery_gap`;
  the head's row has that line and an ID not above `checked`). A waiting head after that read counts from the next
  read that finds the branch at the newest waiting head.

So a delivery whose `after` was already rewound, however late, early or skewed its `pushed_at`, never extends a
confirmed line: it either waits for a read that will not find it (and then ends the line) or ends the line at once.
A rewind or a new default branch ends every proof measured against the old one, also one whose report arrives after
the rewrite (the row's time decides nothing), and the owner's task's next push proves the head anew. In doubt no proof
counts: the pull request falls back to the workgroup's rules. A row without `base_sha` proves nothing.

Every head of a line is an ancestor of the head of the line's newest row (assumption 2): a line begins with one read
head, a waiting head is the result of a plain push from the head of the line's newest row before it, a read row is
written only at the head of the line's newest row, and a clean doubt names no head and moves no row of the line. So a
read that finds the branch at that head proves every head of the line still in the branch, which is why waiting heads
count with it, and why a gap or a late delivery that named no head lets the same line go on. A forced push, a
deletion, another default branch or a delivery that names another newer head begins a new line instead.

The rule rests on these assumptions; if one fails, a proof can count against a head the branch no longer has, until
the next delivery or read ends the line:

1. GitHub's answer reflects every ref update committed more than `STALE_S` seconds before the read began (a stale
   replica answer is younger than that); the read's start and every row's time are the hub's clock (`at`, never
   older than the newest row's), so no clock of GitHub enters the decision. A read that finds exactly the head of a
   waiting newest row needs no such margin: that head cannot be in an answer older than its push, and a push not yet
   delivered is assumption 3.
2. A push GitHub delivers with `forced` false moved the branch forward (its `before` is an ancestor of its `after`).
3. A push whose delivery is lost is found by the next read that begins `STALE_S` seconds after it (it sees another
   head) or by the ledger of lost deliveries; until then the line holds as before the push - for a forced push, the
   window in which a proof against the rewound head still counts.

`pushed_at` (GitHub's clock, the repository's newest push to any branch when the payload was built) is no longer
relied on: a skewed or late value only makes a waiting head a doubt or a doubt a waiting head, and neither counts.

The read keeps the ID of the newest row before it asks GitHub (`newest`), and decides only while that row is still the
newest under the repository's lock (`_LOCK`), which every delivery holds until its transaction ends. With deliveries in
order and correct answers, a head a plain push gave the line counts with the read its own delivery queues
(`handoff.enqueue`, seconds after the delivery), at the latest with the read of the next push, which finds the newest
head and counts every waiting head before it, however dense the pushes; when the read of the last push of a train is
missed, overtaken or gets a stale answer, with the next periodic read (`reconcile_seconds`). After a doubt that names
a head, a train of plain pushes chained from it counts again with the first read that begins `STALE_S` seconds after
the doubt and finds the chain's newest head: within `STALE_S` and one push interval of the doubt, however dense the
pushes. After a doubt without a head (a delivery out of order that is no clean one, a forced push or deletion with
an older time) the chain begins with the next delivery that names a head, so the bound counts from there. Measured
(`test_default_line.py`, pushes 5 and 30 s apart with a lost delivery, a reversed pair, a tie or a payload with a
later push's time): the train counts again at most 60 s plus four push intervals after the troubled push. A doubt
the read itself finds (another head) ends with a read `STALE_S` after it or a chain from it alike.

Why a chain may count `STALE_S` after its doubt although its newest row is younger: every row after the doubt is a
plain push chained from the doubt's head (assumption 2: each an ancestor of the head found), and an answer that
began `STALE_S` after the doubt reflects every ref update before the doubt (assumption 1), so a head the branch had
already left when the doubt was kept cannot be in it; a rewind after the doubt is a delivery the hub sees under the
lock or assumption 3. Beginning at once is not safe: a late, skewed delivery of a rewound push and a chain from it,
confirmed by an answer up to `STALE_S` old, would count the rewound chain.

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
from datetime import datetime, timedelta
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
_NEWEST = (
    "SELECT id, branch, sha, line, stamp, read, checked, clean, at FROM hub.core_default_head WHERE repo_id = %s"
    " ORDER BY id DESC LIMIT 1"
)
"""The repository's newest row, by the index `core_default_head_newest`."""
_LINE_ROW = (
    "SELECT sha, line, branch FROM hub.core_default_head WHERE repo_id = %s AND id < %s AND line IS NOT NULL"
    " ORDER BY id DESC LIMIT 1"
)
"""The line's newest row before a clean doubt, by the index `core_default_head_newest` (its columns include `line`);
only clean doubts lie between them (`default_pushed`)."""
_ANCHOR = "SELECT at FROM hub.core_default_head WHERE id = %s AND repo_id = %s"
"""The hub's time of the doubt a chain began at, by the primary key (`confirm_default`)."""
_DEFAULT_HEAD = (
    "INSERT INTO hub.core_default_head (id, org_id, repo_id, branch, sha, line, read, stamp, checked, clean, at)"
    " SELECT n.id, r.org_id, r.id, %(branch)s, %(sha)s, CASE WHEN %(begins)s THEN n.id ELSE %(line)s END,"
    " %(read)s, %(stamp)s, CASE WHEN %(counts)s THEN n.id ELSE %(checked)s END, %(clean)s, %(at)s"
    " FROM hub.core_repo r"
    " CROSS JOIN LATERAL (SELECT nextval('hub.core_default_head_id_seq') AS id) n WHERE r.id = %(repo)s"
)
"""A row of the line of the repository's default branch (hub migrations `20261229160000_core_default_head` and
`20261229214500_core_default_head_confirmed`): the head, its `line` (null: the doubt; its own ID: a read began
it), whether the hub's read wrote it (only then a proof counts its head), the newest GitHub time of a push the line
knows (`stamp`), the line's newest read row (`checked`: its own ID for a read row on a line), whether the doubts since
then named no head and rewound nothing (`clean`), and the hub's time (`at`, never older than the newest row's). The
order is the IDs, under `_LOCK`; an ID the sequence gave a row that is not written is only a gap."""
_LINE = "SELECT hub.core_default_line(%s)"
"""The current line of the repository (hub migration `20261229214500_core_default_head_confirmed`), null in doubt."""
STALE_S = 60
"""How many seconds after the repository's newest row a read must begin before it may decide on a doubt or on a head
it did not expect (module docstring, assumption 1): longer than any stale answer of GitHub, and than a delivery usually
takes, so a push GitHub made before the newest row is in the answer. A read that finds exactly the head of a waiting
newest row of the line needs no wait (`confirm_default`)."""


@dataclass(frozen=True)
class Newest:
    """The repository's newest row of `hub.core_default_head` (`_NEWEST`)."""

    id: int
    branch: str
    sha: str | None
    line: int | None
    stamp: int | None
    read: bool = False
    checked: int | None = None
    clean: bool = False
    at: datetime | None = None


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

    A delivery never adds a head a proof counts (`read` false; module docstring). The push keeps the line, its head
    waiting for a read, only when it is plain (`forced` exactly false and a head left), starts exactly at the head of
    the line's newest row of the same branch (the newest row, or the line's newest row before clean doubts), and
    `pushed` is newer than the newest push time the line knows (`stamp`; a tie is no newer). After clean doubts the
    waiting row keeps no read row (`checked` null), so the line counts nothing until a read finds its head. Every other
    push - forced, a deleted branch, one that starts elsewhere, one without a time or with an older one, the first one
    after the default branch changed - adds a row in doubt (`line` null), which ends the line until a read
    (`confirm_default`). A doubt from a delivery known to be out of order (no time, or older than `stamp`) names no
    head (`sha` null), so no read can take its head for the newest one; it is `clean` when it is a plain push and
    follows a row of the line (read or waiting) or a clean doubt: a late or repeated delivery of an older push, or a
    second hook's late copy of one. A read that finds the line's newest head then lets the same line go on
    (`_clean_line`). A plain push with a newer time from exactly the head of a doubt, or of a chain's newest row,
    writes a chain row instead (`_chain`: `line` the doubt's ID, `checked` null), on which nothing counts until a read
    `STALE_S` after the doubt finds the chain's newest head (`confirm_default`). A second hook's copy of the newest push
    adds nothing."""
    found = connection.execute(_DEFAULT_BRANCH, (repo,)).fetchone()
    if found is None or found[0] != branch:
        return
    connection.execute(_LOCK, (repo,))
    kept = newest(connection, repo)
    plain = forced is False and after is not None
    if plain and kept is not None and kept.branch == branch and kept.sha == after:
        return
    stamp = kept.stamp if kept is not None else None
    older = pushed is None or (stamp is not None and pushed < stamp)
    newer = plain and not older and pushed != stamp
    base = _line_head(connection, repo, kept, branch)
    keeps = base is not None and base[0] == before and newer
    clean = plain and older and kept is not None and kept.branch == branch and kept.clean
    through = keeps and kept is not None and kept.line is None  # on through clean doubts: no read row stands
    chain = _chain(kept, branch) if newer and not keeps and kept is not None and kept.sha == before else None
    values = {
        "repo": repo,
        "branch": branch,
        "sha": None if older else after,
        "begins": False,
        "line": base[1] if keeps and base is not None else chain,
        "read": False,
        "stamp": _later(stamp, pushed),
        "counts": False,
        "checked": None if through or chain is not None or kept is None else kept.checked,
        "clean": keeps or clean,
        "at": _monotonic(now, kept),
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
    pushed: int | None = None,
) -> bool:
    """What the hub's background read of the repository found of its default branch (`agent_hub.pulls.reader`, in
    the transaction that writes the read): `branch` the default branch GitHub named, `tip` its head when it is a listed
    branch the read asked for (None: not asked), `mark` the ID of the repository's newest row before the read asked
    GitHub (`newest`), `started` the hub's time before that, `pushed` GitHub's newest push time of the repository in
    the same answer (`repository.pushedAt`, epoch seconds; None when it names none), the newest push time the read's
    row keeps (`stamp`).

    A read that names another default branch than the newest row ends the line at once with a row in doubt: a branch
    switched away and back again is in doubt. Otherwise it decides only when it asked for the head and no delivery
    came in after `mark`; and, unless the newest row is a waiting row of the line and the read found exactly its head,
    only when it began `STALE_S` seconds after the newest row (module docstring, assumption 1). A waiting head found
    exactly needs no wait: the answer then reflects at least the newest delivered push, and every row of the line
    before it is a plain push and its ancestor. The newest head of a chain found exactly waits `STALE_S` from the
    chain's doubt (`_anchor_at`), not from the newest row. A read within `STALE_S` that finds anything else writes
    nothing. Then:

    - it found the newest row's head on a line: the same line goes on with the head counted, and every waiting head
      before it (nothing while the newest row is already that read head and the line holds);
    - the newest row is a clean doubt and it found the head of the line's newest row: the same line goes on, its
      waiting heads counted (`_clean_line`);
    - the newest row is a doubt and it found its head: a new line begins there (two observations agree);
    - it found another head: a row in doubt with it, which ends the line, also one that holds (a lost delivery of a
      forced push), and which the next such read confirms.

    True when a head joined a line: the caller has auto-merge decide the repository's pull requests again after the
    commit (`decide_again`)."""
    if branch is None:
        return False
    connection.execute(_LOCK, (repo,))
    kept = newest(connection, repo)
    stamp = _later(kept.stamp if kept is not None else None, pushed)
    row: dict[str, Any] = {
        "repo": repo,
        "branch": branch,
        "sha": tip,
        "begins": False,
        "line": None,
        "read": True,
        "stamp": stamp,
        "counts": False,
        "checked": None,
        "clean": False,
        "at": _monotonic(started, kept),
    }
    if kept is None or kept.branch != branch:
        connection.execute(_DEFAULT_HEAD, row)  # a new repository, or another default branch: in doubt
        return False
    if tip is None or kept.id != mark:
        return False  # nothing asked, or a delivery came in while GitHub answered: the next read decides
    found = tip == kept.sha  # the answer shows the newest row's head
    waiting = found and kept.line is not None and kept.clean and not kept.read  # a waiting head of a counted line
    since = _anchor_at(connection, repo, kept) if found and _chained(kept) else kept.at
    if not waiting and since is not None and started < since + timedelta(seconds=STALE_S):
        return False  # GitHub's answer may still miss what the doubt's or the newest row's push did: a later read
    return _decide(connection, repo, kept, row)


def _decide(connection: Connection, repo: UUID, kept: Newest, row: dict[str, Any]) -> bool:
    """`confirm_default` for a read that may decide: `row` the read's row in doubt; True when a head joined a line."""
    tip = row["sha"]
    if kept.line is not None and kept.sha == tip:
        if kept.read and _holds(connection, repo):
            return False  # the read head the line already counts
        joins: dict[str, Any] = {"line": kept.line}
    elif kept.line is None and (found := _clean_line(connection, repo, kept, tip)) is not None:
        joins = {"line": found}
    elif kept.line is None and kept.sha == tip:
        joins = {"begins": True}
    else:
        connection.execute(_DEFAULT_HEAD, {**row, "checked": kept.checked})  # another head: the line ends
        return False
    connection.execute(_DEFAULT_HEAD, {**row, "counts": True, "clean": True, **joins})
    return True


def _holds(connection: Connection, repo: UUID) -> bool:
    found = connection.execute(_LINE, (repo,)).fetchone()
    return found is not None and found[0] is not None


def _line_head(connection: Connection, repo: UUID, kept: Newest | None, branch: str) -> tuple[str | None, int] | None:
    """The head and line of the line's newest row of `branch`: the newest row itself when it lies on a line, the newest
    row of a line before it when it is a clean doubt (only clean doubts lie between, `_LINE_ROW`); None in doubt."""
    if kept is None or kept.branch != branch or _chained(kept):
        return None
    if kept.line is not None:
        return kept.sha, kept.line
    if not kept.clean:
        return None
    found = connection.execute(_LINE_ROW, (repo, kept.id)).fetchone()
    if found is None or found[1] is None or found[2] != branch:
        return None
    return found[0], int(found[1])


def _chained(kept: Newest) -> bool:
    """Whether `kept` is a row of a chain after a doubt: a line no read has counted yet (`line` the ID of the doubt
    it began at), neither read nor `clean`, as every row of a counted line is (`default_pushed`, `_decide`)."""
    return kept.line is not None and not kept.read and not kept.clean


def _chain(kept: Newest, branch: str) -> int | None:
    """The chain a plain push from the head of `kept` joins: the doubt's own ID when `kept` is a doubt that names a
    head of `branch` (a delivery's or a read's), the chain of `kept` when it is a row of one; None otherwise (a row of
    a counted line, whose rule is `keeps`, or a doubt that names no head: nothing chains from it)."""
    if kept.branch != branch or kept.sha is None:
        return None
    if kept.line is None:
        return kept.id
    return kept.line if _chained(kept) else None


def _anchor_at(connection: Connection, repo: UUID, kept: Newest) -> datetime | None:
    """The hub's time of the doubt the chain of `kept` began at (`_ANCHOR`, by the primary key); the newest row's when
    the doubt is gone."""
    found = connection.execute(_ANCHOR, (kept.line, repo)).fetchone()
    return kept.at if found is None else found[0]


def _clean_line(connection: Connection, repo: UUID, kept: Newest, tip: str) -> int | None:
    """The line the newest row, a clean doubt, follows, when the line's newest row names `tip`; None otherwise.

    Every head of that line is then an ancestor of `tip` (assumption 2): the line began with one read head; each
    further row of it is a read row at the head of the line's newest row, or a waiting row whose push is plain and
    starts at the head of the line's newest row (`default_pushed`, also through clean doubts); and a clean doubt names
    no head and moves no row of the line. So the line's rows form one chain of fast-forwards ending at `tip`, and a
    read that finds the branch at `tip` proves every head of the line still in the branch, the waiting ones after the
    line's newest read row included."""
    base = _line_head(connection, repo, kept, kept.branch) if kept.line is None else None
    return base[1] if base is not None and base[0] == tip else None


def _monotonic(now: datetime, kept: Newest | None) -> datetime:
    """The time of a new row: the hub's clock, never older than the newest row's (`STALE_S` counts from it)."""
    if kept is None or kept.at is None:
        return now
    return max(now, kept.at)


def decide_again(repo: UUID) -> None:
    """After the commit of a new row: the pull requests of `repo` that waited for the proof of their head are decided
    again at once (`hubdecide.again`, memory only, no statement)."""
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - auto-merge imports the outbox's neighbours

    hubdecide.again(repo=repo)
