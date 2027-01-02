"""A check result the hub wrote itself starts the merge decision at once (ADR-695, addendum of 2027-01-02: the hub
merges in the moment the last merge condition is met; a later merge is a defect).

Before, the hub wrote the end of a check of its own to GitHub and then waited for GitHub's delivery, or for the reader,
to learn what it had written. Now it stores the result when GitHub accepted it, from GitHub's own answer to the write
(`accepted`), and the decision follows from there:

- **Stored as its delivery would** (`_store`): with the parser and the writer of the hand-off (`handoff.check_of`,
  `handoff.write_check`, `handoff.recompute_head`), in one short transaction per listed repository, under the lock of
  the commit and that of the heads, in the one order of `agent_hub.pulls.locks`. So a newer run keeps its row, and the
  delivery that follows finds its result there and changes nothing. A change row names the cause `read`: GitHub's
  answer was read, and no delivery has a number for it.
- **Announced as its delivery would** (`handoff.enqueue`, after the commit). Where the result may be the last condition
  of a merge (`decides`, or the checks of the pull request went on from `pending`) and did not fail, its build is also
  asked for without a wait (`told.again`): it is the first of the next pass of `pulls.ready`, which begins now, and it
  decides at its end.
- **Why a build and not the kept facts**: what the end of `agent/ci` changes does not follow from the rows of
  `hub.core_check`. Whether the pull request can be merged is GitHub's own word (`mergeable_state`), which changes with
  the check; and the result counts only under the definition of the checks at the tip of the base, whose digest the run
  carries and no row keeps (`hubfacts._aggregate`, `rules.gate`).
- **Only what says a result** (`RESULTS`): `cancelled` and `error` say that there is none, mostly of a run a newer one
  replaced, whose own delivery may still be on its way; stored first, it would show the head red for a moment. They
  wait for their delivery, as does a run whose answer does not prove the hub's App (`display.apart`).

**The status `agent/migrations`** (`known`) is no condition a merge waits for: the hub writes it only where its own
judgement in the kept facts passes the merge already (`conditions._migrations`). Yet its row moved
`hub.core_pull.changed_at`, so facts that let the head merge became stale through the hub's own word, and the merge
waited for a build. Where the kept facts of every open pull request of the head are fresh, without a failure and say
that the checks passed and the head can be merged (`_OPEN`), one more green status changes none of them: the row is
stored with the time of the newest change these facts know, which moves no `changed_at`
(`hub.core_pull_changed_by()`). Nothing else is hidden by that: any other writer has a later time, also one that
commits after this one, and moves it. In every other case the status is stored like any result.

An error is logged and changes nothing: the delivery and the reader bring the result as before."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.pulls import handoff, told
from agent_hub.pulls.locks import lock_heads
from agent_hub.pulls.queue import Key
from agent_hub.pulls.sync import lock_head

LOG = logging.getLogger("agent_hub.pulls")
FAILURE = "failure"
RESULTS = frozenset({"success", "neutral", FAILURE})
"""The conclusions stored at once (module docstring)."""
_OPEN: LiteralString = (
    "SELECT p.number, p.changed_at, coalesce(f.failure IS NULL AND f.source_read_at >= p.changed_at"
    " AND f.facts ->> 'checks' = 'success' AND f.facts -> 'mergeable' = 'true'::jsonb, false)"
    " FROM hub.core_pull p LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " AND f.head_sha = p.head_sha WHERE p.repo_id = %s AND p.head_sha = %s AND p.state = 'open'"
    " ORDER BY p.number FOR NO KEY UPDATE OF p"
)
"""The open pull requests of a head, locked in the order of their numbers: when each changed last, and whether its kept
facts know that change and say already that the checks passed and the head can be merged."""


@dataclass(frozen=True)
class _Stored:
    """What the result changed: the open pull requests of the head, those whose CI state moved and those where only the
    counts did (`handoff.recompute_head`), the repository where a listed branch did, and whether the kept facts of the
    pull requests stay as fresh as they were, so no build is needed."""

    numbers: list[int]
    moved: list[int]
    counted: list[int]
    branches: list[UUID]
    kept: bool


def _store(connection: Any, repo: handoff.Repo, check: handoff.Check, now: datetime, *, known: bool) -> _Stored | None:
    """Store `check` (module docstring); None where no open pull request has the head or a newer result stands."""
    lock_head(connection, repo.id, check.head_sha)
    lock_heads(connection, repo.id)
    rows = connection.execute(_OPEN, (repo.id, check.head_sha)).fetchall()
    if not rows:
        return None
    kept = known and all(fresh for _, _, fresh in rows)
    at = min(changed for _, changed, _ in rows) if kept else now
    if not handoff.write_check(connection, repo, check, at):
        return None
    branches: list[UUID] = []
    moved, counted = handoff.recompute_head(connection, repo, check.head_sha, None, now, branches=branches)
    return _Stored([int(number) for number, _, _ in rows], moved, counted, branches, kept)


def _tell(repo: UUID, check: handoff.Check, stored: _Stored, *, decides: bool) -> None:
    """After the commit: the build first, so the one pass the announcement begins serves both. What `decides` is always
    announced: an earlier ask that still waits for its time (`told.AGAIN_S`) never holds its build."""
    if check.conclusion != FAILURE and not stored.kept:
        for number in stored.numbers if decides else stored.moved:
            told.TOLD.tell([(repo, number)])  # its tries begin anew
            told.again((repo, number))
    reads = [handoff.Read(Key.pull(repo, number), "check", throttled=True) for number in stored.moved]
    unread = [(repo, number) for number in (stored.numbers if decides else stored.counted)]
    handoff.enqueue(handoff.Reads(reads, unread=unread, branches=stored.branches))


def accepted(
    pool: Any,
    clock: Callable[[], datetime],
    repo: str,
    event: str,
    payload: Mapping[str, Any],
    *,
    decides: bool = False,
    known: bool = False,
) -> int:
    """GitHub accepted a check result the hub wrote: `payload` holds its answer in the form of the delivery `event`
    (`check_run`, or `status` with the commit as `sha`). `decides`: a merge may wait for this result alone; `known`: the
    kept facts say it already (module docstring). In a job, after the write; the repositories it was stored for."""
    check = handoff.check_of(event, payload)
    if check is None or check.apart or check.conclusion not in RESULTS:
        return 0
    count = 0
    try:
        with transaction(pool) as connection:
            repos = handoff.listed_repos(connection, repo)
        for listed in repos:
            with transaction(pool) as connection:
                stored = _store(connection, listed, check, clock(), known=known)
            if stored is not None:
                _tell(listed.id, check, stored, decides=decides)
                count += 1
    except Exception:  # GitHub has the result; its delivery brings it as before
        LOG.exception("pulls.ownresult repo=%s head=%s name=%s not stored", repo, check.head_sha, check.name)
    return count
