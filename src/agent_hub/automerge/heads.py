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
then is still in it now, that is while `base_sha` is an ancestor of the default branch's tip. The hub asks GitHub exactly
that, in the request its reader makes anyway (`agent_hub.pulls.reader`, the first page of a reconciliation): for each
`base_sha` the proofs of the open pull requests need (`wanted`, at most `BASES_MAX`), `defaultBranchRef.compare` with
it as the head (`BEHIND` or `IDENTICAL`, nothing ahead, and compared with exactly the tip the same answer names). The
answer of the newest read stands in `hub.core_repo` (`answered`): when the read began by the hub's clock, before it
asked; the repository's GitHub ID; the default branch; its tip; the bases GitHub named contained.

`hub.core_head_chain` counts a row only when its `base_sha` is one of those bases and nothing since may mean that the
default branch went back:

- the answer is for the repository's current GitHub ID and default branch (`hub.core_repo.github_id`,
  `default_branch`; a repository created again under the same name, or a renamed or switched default branch, has
  another one until a read answers for it);
- no delivery that may mean a step back came at or after `STALE_S` seconds before the read began (`doubted`, by the
  hub's clock when the hub took it): a push to the default branch that is not a plain forward push (forced, deleted,
  created, without a head before) and any push whose repository names another GitHub ID than the hub keeps. A plain
  forward push only adds ancestors to the branch, so it voids nothing. The hub takes no event `repository`: another
  default branch or a repository created again is answered by the next read, which names the new branch or ID. A
  read that names another default branch than the hub kept is a doubt itself, at the time the hub keeps it: a forced
  push of the new branch delivered before it was compared with the old name;
- no push the hub never stored (`hub.gh_delivery_gap`) of the repository's GitHub ID, of none, or of an ID no
  repository of the hub has (a repository created again) was listed at or after `STALE_S` seconds before the read
  began, by `listed_at`, the hub's time its ledger found the gap; GitHub's time of the delivery decides nothing.

The margin of `STALE_S` before the read covers a replica's answer older than the read: a rewind the hub learned of
shortly before the read began may be missing from the answer. Any doubt means no exemption until the next read, and
every read alone gives the proof again: nothing stays in doubt for ever, and nothing is derived from earlier rows.

The one window that remains: from the moment GitHub applies a step back of the default branch (a forced push, a
deletion, another default branch, a repository created again) until the hub commits its first sign of it - the
delivery's hand-off, the ledger's gap, or the next reconciliation, which begins after the step back and answers again
(at the latest `reconcile_seconds` later). A proof measured against a head the step back took away may count in that
window, as before (assumption 3 of the addendum of 2026-12-29). The merge is written for exactly the decided head, and
the executor asks the authority again right before it writes (`owners.holds`).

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

from collections.abc import Sequence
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
"""How many seconds before a read's start a doubt or a gap the hub took voids that read's answer of the ancestry
(module docstring): longer than any stale answer of GitHub. `hub.core_head_chain` names the same minute (hub migration
`20261230100000_core_default_ancestry`)."""
BASES_MAX = 50
"""The most heads of the default branch a read asks GitHub about (`wanted`), the newest pushes first, and the most
`hub.core_repo.ancestry_bases` keeps (its check): a proof that rests on another one has none until a later read asks for
it, so the bound only delays an exemption, never gives one."""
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
_WANTED = (
    "WITH RECURSIVE proof (head_sha, base_sha, at, boundaries) AS ("
    " SELECT x.head_sha, x.base_sha, x.at, x.boundaries FROM (SELECT DISTINCT p.head_sha FROM hub.core_pull p"
    " WHERE p.repo_id = %(repo)s AND p.state = 'open' AND p.head_sha IS NOT NULL) h"
    " CROSS JOIN LATERAL (" + _WRITE + "h.head_sha" + _NEWEST + ") x"
    " UNION"
    " SELECT x.head_sha, x.base_sha, x.at, x.boundaries FROM proof"
    " CROSS JOIN LATERAL unnest(proof.boundaries) AS b (sha) CROSS JOIN LATERAL (" + _WRITE + "b.sha" + _NEWEST + ") x"
    ") SELECT base_sha FROM proof WHERE base_sha IS NOT NULL GROUP BY base_sha ORDER BY max(at) DESC, base_sha"
    " LIMIT %(n)s"
)
"""The heads of the default branch the proofs of the repository's open pull requests rest on (`wanted`): from the head
of each open pull request (`core_pull_open_class`) over the newest owner's row of each head and, recursively, of each
of its boundaries; `UNION` keeps each row once, so a cycle ends. The newest pushes first, at most `BASES_MAX`."""
_ANSWERED = (
    "UPDATE hub.core_repo SET ancestry_read_at = %(began)s, ancestry_github_id = %(github_id)s,"
    " ancestry_branch = %(branch)s, ancestry_tip = %(tip)s, ancestry_bases = %(bases)s,"
    " ancestry_doubt_at = CASE WHEN default_branch IS DISTINCT FROM %(branch)s"
    "   THEN GREATEST(ancestry_doubt_at, %(now)s) ELSE ancestry_doubt_at END"
    " WHERE id = %(repo)s AND (ancestry_read_at IS NULL OR ancestry_read_at < %(began)s)"
)
"""The answer of a read (`answered`), by the primary key; an older read never replaces a newer one. A read that finds
another default branch than the hub kept until then is a doubt itself, at the hub's time it keeps the answer: a forced
push of the new default branch delivered before it was not taken as one (`doubted` compares with the branch the hub
kept), so only a read that begins `STALE_S` after this one counts."""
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
    return found[0] if stored.rowcount > 0 else None


def wanted(connection: Connection, repo: UUID) -> list[str]:
    """The heads of the default branch the reader asks GitHub about (`_WANTED`, module docstring), before it asks."""
    rows = connection.execute(_WANTED, {"repo": repo, "n": BASES_MAX}).fetchall()
    return [str(row[0]) for row in rows]


def answered(
    connection: Connection,
    repo: UUID,
    *,
    github_id: int | None,
    branch: str | None,
    tip: str | None,
    bases: Sequence[str],
    began: datetime,
    now: datetime,
) -> bool:
    """Keep what the hub's read of the repository found (`agent_hub.pulls.reader`, first in the transaction that writes
    the read, before the rows of the repository and its branches): GitHub's ID of the repository, the default branch,
    its tip and the asked heads GitHub named contained in it (`bases`), and `began`, the hub's time before the read asked
    GitHub; `now` the hub's time it keeps the answer (`_ANSWERED`: another default branch is a doubt). An older read
    never replaces a newer one. True when this answer names a base: the caller has auto-merge decide the repository's
    pull requests again after the commit (`decide_again`)."""
    kept = sorted(set(bases))[:BASES_MAX] if branch is not None and tip is not None else []
    values = {
        "repo": repo,
        "began": began,
        "now": now,
        "github_id": github_id if github_id is not None and github_id > 0 else None,
        "branch": branch,
        "tip": tip,
        "bases": kept,
    }
    return connection.execute(_ANSWERED, values).rowcount > 0 and bool(kept)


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
