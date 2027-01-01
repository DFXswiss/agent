"""What came of a release a person's own account merges (ADR-3726, ADR-1821 section 16; the job `personacts.settle`).

The merge executor never claims such a request (`merge_request.person_act`): the central executor writes the merge with
the person's account and reports a plain outcome. Whether GitHub merged, only the hub's own facts say (rule E-93):

- `merged`: the reader keeps the pull request as merged at exactly the head, and the mirror its merge commit. This wins
  over every reported outcome, so a lost answer never hides a merge.
- `refused` with the executor's reason, when it reported that nothing was written. `act_unclear` - GitHub's answer was
  lost - waits `UNCLEAR` for the facts first, and so does every refusal of a request that took the place of one a
  cancel stopped while it waited for the facts of a merge that may have gone through (`merge_request.unconfirmed_at`,
  `merging.requests._end_stopped`): that merge makes GitHub refuse the person's, and its facts may come later (Review
  1 of #4445 at 3807646f). Every other refusal ends the request at once, and the person's next own merge of the pull
  request ends such a wait at once as well (`merging.requests._end_refused`).
- `refused` `act_unanswered`, when no outcome came within `store.ANSWER_WITHIN` and the facts had `UNCLEAR` more.
  Each pass first ends the acts without an outcome (`store.unanswered`, every kind of act) and marks the rights that
  became too old (`rights.expire`), so the pages show both as they are stored (KONZEPT E-101).
- `refused` `act_unconfirmed`, when the executor reported the merge and the facts did not show it within `CONFIRM`.
- `cancelled`, for a request that took the place of one whose merge may have gone through and that a cancel marked
  before its write (`merging.requests.cancel`): it carries that uncertainty on, so it waits `UNCLEAR` from its mark
  (`unconfirmed_at`) for the facts of that merge and ends `merged` with them, else `cancelled` (`withdrawn`; Review 2
  of #4445 at 3f45d4e5, finding 3). The cancel holds its write back for good (`release.held`).

After each refusal the same release text may be approved again (`release.review.RENEWABLE`).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.merging import requests
from agent_hub.personacts import rights, store
from agent_hub.personacts.outcomes import DONE, UNANSWERED, UNCONFIRMED

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.personacts")
UNCLEAR = timedelta(minutes=10)
CONFIRM = timedelta(minutes=30)
PER_PASS = 50
DUE = (
    "SELECT m.id, a.outcome, a.outcome_at, CASE WHEN p.state = 'merged' AND p.head_sha = m.head_sha"
    " THEN g.merge_sha END, m.unconfirmed_at, m.cancel_requested AND a.written_at IS NULL"
    " FROM hub.merge_request m JOIN hub.person_act a ON a.id = m.person_act"
    " LEFT JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = m.repo AND r.unlisted_at IS NULL"
    " AND r.coordinated"
    " LEFT JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number"
    " LEFT JOIN hub.gh_pull g ON g.repository_id = r.github_id AND g.number = m.number AND g.merged"
    " AND g.owner = split_part(r.full_name, '/', 1) AND g.head_sha = m.head_sha"
    " WHERE m.person_act IS NOT NULL AND m.state = 'queued' ORDER BY m.id LIMIT %s FOR UPDATE OF m SKIP LOCKED"
)
"""The waiting requests (`merge_request_person_act`, a few at most), each with its act and the facts by their keys: the
merge commit only where the reader keeps the pull request merged at exactly the request's pinned head and the mirror
names that commit for the same head (`executor._MERGED_KNOWN` alike), so a merge of another head is never recorded for
this one (Review 2 of #4452, finding 4)."""
_MERGED = (
    "UPDATE hub.merge_request SET state = 'merged', reason = NULL, merge_sha = %s, updated_at = %s, ended_at = %s"
    f" WHERE id = %s RETURNING {requests.COLUMNS}"
)
_REFUSED = (
    "UPDATE hub.merge_request SET state = 'refused', reason = %s, blockers = ARRAY[%s::text], updated_at = %s,"
    f" ended_at = %s WHERE id = %s RETURNING {requests.COLUMNS}"
)
_CANCELLED = (
    "UPDATE hub.merge_request SET state = 'cancelled', reason = 'cancelled', updated_at = %s, ended_at = %s"
    f" WHERE id = %s RETURNING {requests.COLUMNS}"
)
"""End a request a cancel marked before its write (`withdrawn`): the primary key."""
CANCELLED = "cancelled"


def refusal(outcome: str | None, at: datetime | None, now: datetime, *, hides: bool = False) -> str | None:
    """Why a merge the facts do not show ends refused now, None while it waits (module docstring); `hides`: the
    request took the place of one whose merge may have gone through, so every refusal waits `UNCLEAR` for the facts."""
    if outcome is None or at is None:
        return None  # `store.unanswered` ends it first
    if outcome == DONE:
        return UNCONFIRMED if at + CONFIRM <= now else None
    if outcome in ("act_unclear", UNANSWERED) or hides:
        return outcome if at + UNCLEAR <= now else None
    return outcome


def withdrawn(began: datetime, now: datetime) -> str | None:
    """Why a request a cancel marked before its write ends now, None while it waits: it took the place of one whose
    merge may have gone through (`merging.requests.cancel`, `unconfirmed_at` = `began`), so it waits `UNCLEAR` from
    then for the facts of that merge and ends `cancelled` without them; the cancel holds its write back for good
    (`release.held`), so no outcome of the act can show a merge of its own (Review 2 of #4445 at 3f45d4e5, finding
    3)."""
    return CANCELLED if began + UNCLEAR <= now else None


def settle(connection: Connection, now: datetime, done: list[UUID] | None = None) -> int:
    """End every waiting request whose merge is known (module docstring); how many ended. `done` collects them, which
    the caller notes after its commit (`merging.requests.note_ended`)."""
    ended = 0
    for ident, outcome, at, sha, began, marked in connection.execute(DUE, (PER_PASS,)).fetchall():
        withdrawing = bool(marked) and began is not None
        if sha is not None:
            state, result = "merged", "ok"
            row = connection.execute(_MERGED, (sha, now, now, ident)).fetchone()
        elif withdrawing:
            if withdrawn(began, now) is None:
                continue
            state, result = CANCELLED, "denied"
            row = connection.execute(_CANCELLED, (now, now, ident)).fetchone()
        else:
            reason = refusal(outcome, at, now, hides=began is not None)
            if reason is None:
                continue
            state, result = "refused", "denied"
            row = connection.execute(_REFUSED, (reason, reason, now, now, ident)).fetchone()
        if row is not None:  # the row is locked, so it is there
            requests.audit(connection, row, state, now=now, actor=None, result=result)
            ended += 1
            if done is not None:
                done.append(ident)
    return ended


def collect(context: Any) -> int:
    """The job `personacts.settle`: one pass in its own transaction. After its commit, never after a rollback, each
    end is noted for the coordinator's next step (`merging.requests.note_ended`)."""
    done: list[UUID] = []
    with transaction(context.pool) as connection:
        now = context.clock()
        rights.expire(connection, now)
        store.unanswered(connection, now, PER_PASS)
        ended = settle(connection, now, done)
    for request in done:
        requests.note_ended(context.pool, request)
    if ended:
        LOG.info("personacts.settle ended=%d", ended)
    return ended
