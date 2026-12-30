"""The heads the platform's writes published in the core repositories, for the merge owner's exemption (ADR-695,
addenda of 2026-12-29 and 2026-12-30; `agent_hub.automerge.owners.HEAD_OWN`, table `hub.core_head_write`, function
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

**The default branch: GitHub answers the ancestry, the hub derives none** (addendum of 2026-12-30, hub migration
`20261230100000_core_default_ancestry`). A row's walk stopped at the commits of the default branch as it was at the
push, whose head it names (`base_sha`). The walk proves the row's part only while every commit of the default branch
then is still in it now, that is while `base_sha` is an ancestor of the default branch's tip. The hub asks GitHub
exactly that, in the request its reader makes anyway (`agent_hub.pulls.reader`, the first page of a reconciliation),
and keeps the answer per base (`hub.core_default_answer`, `answered`). Each read asks (`wanted`, `Ask`):

1. the tip of the default branch the newest kept read found (`hub.core_repo.ancestry_tip`): the guard below, and the
   probe whether GitHub takes a commit as `headRef` at all (the tip compared with itself must be `IDENTICAL`);
2. the bases without a valid answer: those a push of the owner's task named (`published`) and those the walk of a
   slice of the open pull requests found (`PULLS_PER_READ` pull requests after `hub.core_repo.ancestry_cursor`, at most
   `DEPTH` rows of the way back of each); the ones never asked first, then the ones this read's walk named, then the
   others (bases of heads no open pull request may have any more), each asked longest ago first;
3. then the bases with a valid answer asked longest ago, renewed; at most `BASES_PER_READ` bases in all.

A base is contained when GitHub's `defaultBranchRef.compare` with it as the head is `BEHIND` or `IDENTICAL`, nothing
ahead, compared with exactly the base and exactly the tip the same answer names (where GitHub does not take a commit
there, the reader asks its REST compare `/repos/{repo}/compare/{tip}...{base}` instead, at most `REST_MAX` a read).
A read keeps its answers only when it began after the newest kept read and asked exactly its tip; then the tip it asked
being contained in the tip it found chains every answer kept before to the current tip, so a kept answer stays true
until a sign of a step back. `hub.core_head_chain` counts a row only when its answer found its `base_sha` contained in a
read that began more than `STALE_S` seconds after the newest of these signs (`hub.core_default_since`), and only while
the newest kept read is of the repository's current GitHub ID and default branch (`hub.core_repo.github_id`,
`default_branch`; a repository created again under the same name, or a renamed or switched default branch, has another
one until a read answers for it). The signs, each the hub's time it took it (`ancestry_doubt_at`):

- a delivery (`doubted`): a push to the default branch that is not a plain forward push (forced, deleted, created,
  without a head before) and any push whose repository names another GitHub ID than the hub keeps. A plain forward
  push only adds ancestors to the branch, so it voids nothing. The hub takes no event `repository`: another default
  branch or a repository created again is answered by the next read, which names the new branch or ID;
- a read (`answered`) that names another default branch or another GitHub ID than the hub kept (a forced push of the
  new branch delivered before it was compared with the old name), in which the tip it asked is not contained in the
  tip it found (a step back GitHub applied whatever the hub received of it, also a forced push whose delivery was
  lost), or in which a base an earlier read found contained is not any more: a stale answer of a read begun less than
  `STALE_S` seconds later can then not bring the old state back;
- a push the hub never stored (`hub.gh_delivery_gap`) of the repository's GitHub ID, of none, or of an ID no
  repository of the hub has (a repository created again), by `listed_at`, the hub's time its ledger found the gap:
  live from `STALE_S` seconds before the newest kept read on, and folded into `ancestry_doubt_at` by the next kept read;
  GitHub's time of the delivery decides nothing.

The margin of `STALE_S` covers a replica's answer older than the read: a rewind the hub learned of shortly before the
read began may be missing from the answer. Any sign voids every answer kept before at once, and new reads give the
proof again, so nothing stays in doubt for ever, and nothing is derived from earlier rows. At most `ANSWERS_MAX`
answers per repository stay, the ones the walk and the pushes named longest ago go first: a proof that needs one gone
has none until a later read asks for it again, so the bounds only delay an exemption, never give one.

The window that remains: from the moment GitHub applies a step back (a forced push, a deletion, another default
branch, a repository created again) until the hub commits its first sign of it: the hand-off of a delivery it can
recognise, the ledger's gap, the old hub's row in doubt, or a reconciliation that began a minute after the step back
(ADR-695 addendum of 2026-12-30). A proof measured against a head the step back took away may count in that window, as
before; the merge is written for exactly the decided head, and the executor asks the authority again right before it
writes (`owners.holds`).

Assumptions: GitHub's answer reflects every ref update committed more than `STALE_S` seconds before the read began;
a push GitHub delivers with `forced` false and a head before moved the branch forward; the hub's clock does not go
back by more than `STALE_S` seconds between a read's start and a later delivery. Only the hub's clock is compared with
the hub's clock.

The rows of `hub.core_default_head` (the line of migrations `20261229160000_core_default_head` and
`20261229214500_core_default_head_confirmed`) count for nothing any more, whenever they were written. While the hub of
before still writes them during the rollout, a row it adds in doubt sets the doubt as `doubted` would (trigger
`core_default_head_doubt`).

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

from collections.abc import Mapping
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
STALE_S = 60
"""How many seconds after a sign of a step back a read must begin for its answers of the ancestry to count (module
docstring): longer than any stale answer of GitHub. `hub.core_default_since` names the same minute (hub migration
`20261230100000_core_default_ancestry`)."""
BASES_PER_READ = 16
"""The most bases a read asks GitHub about besides the tip (`wanted`): the answers stay per base, so a read asks only
what has no valid answer and renews a few; 16 compare fields keep the first page of a reconciliation, whose cost at
GitHub is not measured with them, close to the page without them (a third of the 50 before), and a proof of 200 heads
with 200 bases still has all its answers after 13 reads."""
PULLS_PER_READ = 5
"""The open pull requests a read walks the way back of (`wanted`, after `hub.core_repo.ancestry_cursor`, then from the
start): every open pull request is walked again after at most ceil(open / 5) reads, a base of a push of the owner's
task is asked at the next read without a walk (`published`)."""
DEPTH = 200
"""The most rows of the way back of one open pull request the walk takes: the most `hub.core_head_chain` proves (a way
of more rows proves nothing), so no base a proof could need is left out."""
ANSWERS_MAX = 4000
"""The most answers `hub.core_default_answer` keeps per repository (`answered` removes the ones named longest ago):
20 times the bases of the longest proof; a proof that needs a removed one has none until the walk names it again."""
FOUND_MAX = PULLS_PER_READ * (DEPTH + 1)
"""The most bases one walk names (`wanted`): every row of the slice, so the walk leaves none out."""
REST_MAX = 4
"""The most REST comparisons a read makes where GitHub does not take a commit as `headRef` (`agent_hub.pulls.reader`):
the kept tip when the tip moved, then the bases without a valid answer, the ones waiting longest first."""
_KEPT = "SELECT ancestry_tip, ancestry_cursor FROM hub.core_repo WHERE id = %s"
"""The tip and the cursor of the walk the newest kept read left (`wanted`), by the primary key."""
_SLICE = (
    "SELECT p.number, p.head_sha FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.state = 'open'"
    " AND p.head_sha IS NOT NULL AND p.number > %(after)s AND p.number <= %(until)s ORDER BY p.number LIMIT %(n)s"
)
"""The next open pull requests by number (`core_pull_open_class`'s sibling `(repo_id, number) WHERE open`)."""
_SINCE = "(SELECT hub.core_default_since(%(repo)s))"
"""From when an answer counts (hub migration `20261230100000_core_default_ancestry`), once per statement."""
_OPEN = (
    "SELECT a.base, a.asked_at IS NULL FROM hub.core_default_answer a WHERE a.repo_id = %(repo)s"
    " AND (a.contained_at IS NULL OR NOT a.contained_at > " + _SINCE + ")"
    " ORDER BY a.asked_at NULLS FIRST, a.wanted_at, a.base LIMIT %(n)s"
)
"""The bases without a valid answer, never asked first, then asked longest ago (`core_default_answer_asked`)."""
_RENEW = (
    "SELECT a.base FROM hub.core_default_answer a WHERE a.repo_id = %(repo)s AND a.contained_at > "
    + _SINCE
    + " ORDER BY a.asked_at NULLS FIRST, a.wanted_at, a.base LIMIT %(n)s"
)
"""The bases with a valid answer, asked longest ago (`core_default_answer_asked`)."""
_KNOWN = (
    "SELECT a.base, a.contained_at > " + _SINCE + ", a.asked_at FROM hub.core_default_answer a"
    " WHERE a.repo_id = %(repo)s AND a.base = ANY (%(bases)s)"
)
"""Which of the bases a walk found have an answer row, whether it is valid and when it was asked, by the primary key."""
_WRITE = (
    "SELECT x.head_sha, x.base_sha, x.at, x.boundaries FROM hub.core_head_write x"
    " WHERE x.repo_id = %(repo)s AND x.boundaries IS NOT NULL"
    " AND EXISTS (SELECT 1 FROM hub.task tk JOIN hub.org_merge_owner mo ON mo.org_id = x.org_id"
    " AND mo.person_id = tk.owner_id AND mo.ended_at IS NULL WHERE tk.id = x.task_id) AND x.head_sha = "
)
_NEWEST = " ORDER BY x.at DESC, x.operation_id DESC LIMIT 1"
"""`_WRITE` and `_NEWEST` around a head: the newest row with boundaries of the head written by a task of a merge owner
of the row's organization, as `hub.core_head_chain` takes the newest row of a head; one probe of
`core_head_write_head`, the task and the setting by their keys."""
_WALK = (
    "SELECT w.base_sha FROM unnest(%(heads)s::text[]) AS h (sha) CROSS JOIN LATERAL ("
    " WITH RECURSIVE proof (head_sha, base_sha, at, boundaries) AS ("
    " SELECT x.head_sha, x.base_sha, x.at, x.boundaries FROM (" + _WRITE + "h.sha" + _NEWEST + ") x"
    " UNION"
    " SELECT x.head_sha, x.base_sha, x.at, x.boundaries FROM proof"
    " CROSS JOIN LATERAL unnest(proof.boundaries) AS b (sha) CROSS JOIN LATERAL (" + _WRITE + "b.sha" + _NEWEST + ") x"
    ") SELECT proof.base_sha, proof.at FROM proof LIMIT %(depth)s"
    ") w WHERE w.base_sha IS NOT NULL GROUP BY w.base_sha ORDER BY max(w.at) DESC, w.base_sha LIMIT %(n)s"
)
"""The heads of the default branch the proofs of a slice of open pull requests rest on (`wanted`): from each head of
the slice over the newest owner's row of each head and, recursively, of each of its boundaries; `UNION` keeps each row
once, so a cycle ends, and each head's way stops after `DEPTH` + 1 rows, before the bases are gathered. So the walk
takes at most `PULLS_PER_READ` x (`DEPTH` + 1) probes of `core_head_write_head`, however many pull requests are open
and however long their ways are."""
_LOCKED = (
    "SELECT github_id, default_branch, ancestry_read_at, ancestry_github_id, ancestry_branch, ancestry_tip"
    " FROM hub.core_repo WHERE id = %s FOR NO KEY UPDATE"
)
"""The repository's row before a read keeps its answers (`answered`), first in the read's transaction, by the primary
key: two reads of one repository keep theirs one after the other."""
_WAS_CONTAINED = (
    "SELECT 1 FROM hub.core_default_answer WHERE repo_id = %(repo)s AND base = ANY (%(bases)s)"
    " AND contained_at IS NOT NULL LIMIT 1"
)
"""Whether a read found one of the bases contained before (`answered`), by the primary key."""
_DOUBT = (
    "UPDATE hub.core_repo SET ancestry_cursor = %(cursor)s,"
    " ancestry_doubt_at = CASE WHEN %(doubt)s THEN GREATEST(ancestry_doubt_at, %(now)s) ELSE ancestry_doubt_at END"
    " WHERE id = %(repo)s"
)
"""Every read: where the next walk goes on, and the read's sign of a step back at the hub's time it keeps it
(`answered`)."""
_GAP = (
    "SELECT max(g.listed_at) FROM hub.gh_delivery_gap g WHERE (g.event = 'push' OR g.event IS NULL)"
    " AND g.listed_at >= COALESCE(r.ancestry_read_at, %(began)s) - interval '60 seconds'"
    " AND g.closed_by IS DISTINCT FROM 'stored' AND g.reason <> 'owner'"
    " AND (g.repository_id IS NULL OR g.repository_id = r.github_id"
    " OR NOT EXISTS (SELECT 1 FROM hub.core_repo o WHERE o.github_id = g.repository_id))"
)
"""The newest gap of a push the hub never stored that concerns the repository, listed since a minute before the newest
kept read (`gh_delivery_gap_listed_push`), as `hub.core_default_since` reads them."""
_READ = (
    "UPDATE hub.core_repo r SET ancestry_read_at = %(began)s, ancestry_github_id = %(github_id)s,"
    " ancestry_branch = %(branch)s, ancestry_tip = %(tip)s,"
    " ancestry_doubt_at = GREATEST(r.ancestry_doubt_at, (" + _GAP + "))"
    " WHERE r.id = %(repo)s"
)
"""A read that keeps its answers (`answered`), by the primary key: it becomes the newest kept read, and the gaps listed
since a minute before the one before it are folded into the doubt (`hub.core_default_since` reads the ones from a minute
before this one on)."""
_ANSWER = (
    "UPDATE hub.core_default_answer a SET asked_at = %(began)s,"
    " contained_at = CASE WHEN u.state THEN %(began)s WHEN u.state IS NULL THEN a.contained_at END"
    " FROM unnest(%(bases)s::text[], %(states)s::boolean[]) AS u (base, state)"
    " WHERE a.repo_id = %(repo)s AND a.base = u.base RETURNING u.state"
)
"""The answers of a kept read, by the primary key: contained, outside (no answer that counts until a read finds it
contained again) or no answer (the one before stays); each asked base goes to the end of the queue. The asked tip
answers its own row only where a push or the walk named it as a base."""
_WANTED = (
    "INSERT INTO hub.core_default_answer AS a (org_id, repo_id, base, wanted_at)"
    " SELECT r.org_id, r.id, u.base, %(now)s FROM hub.core_repo r CROSS JOIN unnest(%(bases)s::text[]) AS u (base)"
    " WHERE r.id = %(repo)s ON CONFLICT (repo_id, base) DO UPDATE SET wanted_at = GREATEST(a.wanted_at, %(now)s)"
)
"""The bases a walk or a push named (`answered`, `published`): new ones wait for their first answer."""
_TRIM = (
    "DELETE FROM hub.core_default_answer d WHERE d.repo_id = %(repo)s AND d.base IN ("
    " SELECT a.base FROM hub.core_default_answer a WHERE a.repo_id = %(repo)s"
    " ORDER BY a.wanted_at DESC, a.base OFFSET %(keep)s LIMIT %(n)s)"
)
"""The answers beyond the `ANSWERS_MAX` named most recently (`core_default_answer_wanted`): a read adds at most
`FOUND_MAX` and removes as many, so a repository keeps at most `ANSWERS_MAX` after every read."""
_DOUBTED = (
    "UPDATE hub.core_repo SET ancestry_doubt_at = GREATEST(ancestry_doubt_at, %(now)s)"
    " WHERE id = %(repo)s AND ((default_branch = %(branch)s AND NOT %(plain)s)"
    " OR github_id IS DISTINCT FROM %(github_id)s)"
)
"""A delivery that may mean the default branch went back (`doubted`), by the primary key: the newest such time by the
hub's clock."""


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
    if stored.rowcount > 0 and base is not None:
        # the next read asks GitHub about the base at once, without waiting for the walk (`wanted`)
        connection.execute(_WANTED, {"repo": found[0], "bases": [base], "now": at})
    return found[0] if stored.rowcount > 0 else None


@dataclass(frozen=True)
class Ask:
    """What a read asks GitHub about the default branch (`wanted`, module docstring)."""

    tip: str | None
    """The tip the newest kept read found (`hub.core_repo.ancestry_tip`), None before the first."""
    bases: tuple[str, ...] = ()
    """The bases, at most `BASES_PER_READ`, never the tip: the ones without a valid answer first."""
    waiting: int = 0
    """How many of `bases`, from the first, have no valid answer (the REST fallback asks only these)."""
    found: tuple[str, ...] = ()
    """The bases the walk of this read named, kept as wanted whatever GitHub answers."""
    cursor: int | None = None
    """The number of the last open pull request the walk took, where the next one goes on; None without one."""

    @property
    def asked(self) -> tuple[str, ...]:
        """The commits the first page compares with the default branch: the tip first, then the bases."""
        return ((self.tip,) if self.tip is not None else ()) + self.bases


def wanted(connection: Connection, repo: UUID) -> Ask:
    """What the reader asks GitHub about the default branch (module docstring), before it asks: the kept tip, the bases
    without a valid answer (never asked first: `_OPEN` and the ones the walk of the next `PULLS_PER_READ` open pull
    requests found that have no row yet; then the others the walk found, asked longest ago first: `_KNOWN`; then the
    other rows asked longest ago: `_OPEN`), then renewals (`_RENEW`). Read only."""
    kept = connection.execute(_KEPT, (repo,)).fetchone()
    if kept is None:
        return Ask(None)
    tip = None if kept[0] is None else str(kept[0])
    after = int(kept[1] or 0)
    slice_ = {"repo": repo, "after": after, "until": 2**31 - 1, "n": PULLS_PER_READ}
    pulls = connection.execute(_SLICE, slice_).fetchall()
    if len(pulls) < PULLS_PER_READ and after > 0:  # from the start again, up to where this one began
        slice_ |= {"after": 0, "until": after, "n": PULLS_PER_READ - len(pulls)}
        pulls += connection.execute(_SLICE, slice_).fetchall()
    heads_of = sorted({str(row[1]) for row in pulls})
    walk = {"repo": repo, "heads": heads_of, "depth": DEPTH + 1, "n": FOUND_MAX}
    found = [str(row[0]) for row in connection.execute(_WALK, walk).fetchall()] if heads_of else []
    rows = connection.execute(_OPEN, {"repo": repo, "n": BASES_PER_READ + 1}).fetchall()
    known: dict[str, tuple[bool, float | None]] = {}
    if found:
        for base, valid, asked_at in connection.execute(_KNOWN, {"repo": repo, "bases": found}).fetchall():
            known[str(base)] = (valid is True, None if asked_at is None else asked_at.timestamp())
    never = [str(base) for base, unasked in rows if unasked]
    asked_before = [str(base) for base, unasked in rows if not unasked]
    new = [base for base in found if base not in known]
    # the bases the walk named without a valid answer, asked longest ago first: before the other rows without one, which
    # may be the bases of heads no open pull request has any more, so a proof of the slice is never starved by them
    needed = sorted(
        (base for base in found if base in known and not known[base][0]),
        key=lambda base: (known[base][1] is not None, known[base][1] or 0.0, base),
    )
    waiting = [base for base in dict.fromkeys(never + new + needed + asked_before) if base != tip]
    bases = waiting[:BASES_PER_READ]
    if len(bases) < BASES_PER_READ:
        renew = connection.execute(_RENEW, {"repo": repo, "n": BASES_PER_READ - len(bases) + 1}).fetchall()
        bases += [str(row[0]) for row in renew if str(row[0]) not in bases and str(row[0]) != tip]
    bases = bases[:BASES_PER_READ]
    cursor = int(pulls[-1][0]) if pulls else None
    return Ask(tip, tuple(bases), min(len(waiting), BASES_PER_READ), tuple(found), cursor)


def unsupported(ask: Ask, tip: str | None, answers: Mapping[str, bool | None]) -> bool:
    """Whether GitHub's answer shows that it does not take a commit as `headRef` (module docstring): the kept tip is the
    tip GitHub names, and its comparison with itself is not `IDENTICAL` (null or an error)."""
    return ask.tip is not None and ask.tip == tip and answers.get(ask.tip) is not True


def answered(
    connection: Connection,
    repo: UUID,
    *,
    ask: Ask,
    github_id: int | None,
    branch: str | None,
    tip: str | None,
    answers: Mapping[str, bool | None] | None,
    began: datetime,
    now: datetime,
) -> bool:
    """Keep what the hub's read of the repository found (`agent_hub.pulls.reader`, first in the transaction that writes
    the read, before the rows of the repository and its branches; module docstring): GitHub's ID of the repository,
    the default branch and its tip, and per commit of `ask.asked` GitHub answered: True contained, False outside, None
    no answer (`answers`; None when the read asked nothing, such as a first page asked again without the comparisons).
    `began` is the hub's time before the read asked GitHub, `now` the one it keeps the answers.

    Every read keeps the bases its walk found and where the next walk goes on, removes the answers beyond `ANSWERS_MAX`,
    and keeps its sign of a step back at `now`: another GitHub ID or default branch than the hub kept, the asked tip not
    contained in the tip found, or a base found contained before now outside. Only a read that began after the newest
    kept read and asked exactly its tip keeps its answers and becomes the newest kept read. True when it kept a base
    contained (whether it counts is `hub.core_head_chain`'s to say): the caller has auto-merge decide the repository's
    pull requests again after the commit (`decide_again`)."""
    row = connection.execute(_LOCKED, (repo,)).fetchone()
    if row is None:
        return False
    kept_id, kept_branch, read_at, answer_id, answer_branch, kept_tip = row
    named = github_id if github_id is not None and github_id > 0 else None
    doubt = (kept_id is not None and named != kept_id) or branch != kept_branch
    doubt = doubt or (answer_id is not None and named != answer_id)
    doubt = doubt or (answer_branch is not None and branch != answer_branch)
    states = dict(answers or {})
    if answers is not None and ask.tip is not None:
        # the tip the read asked is no longer in the one it found: the branch went back, whatever the hub received
        doubt = doubt or tip is None or (tip != ask.tip and states.get(ask.tip) is not True)
    outside = [base for base in ask.bases if states.get(base) is False]
    if outside and not doubt:
        doubt = connection.execute(_WAS_CONTAINED, {"repo": repo, "bases": outside}).fetchone() is not None
    connection.execute(_DOUBT, {"repo": repo, "cursor": ask.cursor, "doubt": doubt, "now": now})
    keep = (
        answers is not None
        and tip is not None
        and branch is not None
        and (read_at is None or read_at < began)
        and (None if kept_tip is None else str(kept_tip)) == ask.tip
    )
    if ask.found:
        connection.execute(_WANTED, {"repo": repo, "bases": list(ask.found), "now": now})
    contained = False
    if keep:
        values = {"repo": repo, "began": began, "github_id": named, "branch": branch, "tip": tip}
        connection.execute(_READ, values)
        # the kept tip's own answer also answers it as a base: an owner's push on the tip of a quiet default branch
        asked = [base for base in ask.asked if base in states]
        answer = {"repo": repo, "began": began, "bases": asked, "states": [states[base] for base in asked]}
        contained = any(row[0] is True for row in connection.execute(_ANSWER, answer).fetchall())
    connection.execute(_TRIM, {"repo": repo, "keep": ANSWERS_MAX, "n": FOUND_MAX})
    return contained


def doubted(
    connection: Connection,
    repo: UUID,
    *,
    branch: str | None,
    plain: bool,
    github_id: int | None,
    now: datetime,
) -> None:
    """Keep the hub's time of a delivery that may mean the default branch went back (module docstring;
    `agent_hub.pulls.handoff`, in the delivery's transaction): a push to `branch`, the repository's default branch, that
    is not `plain` (`forced` exactly false, a head before and a head left), or a push whose repository names another
    GitHub ID than the hub keeps (`github_id` of the payload; none named counts as another)."""
    values = {"repo": repo, "branch": branch, "plain": plain, "github_id": github_id, "now": now}
    connection.execute(_DOUBTED, values)


def decide_again(repo: UUID) -> None:
    """After the commit of a new row or answer: the pull requests of `repo` that waited for the proof of their head are
    decided again at once (`hubdecide.again`, memory only, no statement)."""
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - auto-merge imports the outbox's neighbours

    hubdecide.again(repo=repo)
