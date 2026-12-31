"""The reads and the one write of the shadow job (ADR-1661 step 2): `hub.core_pull` in, `hub.core_pull_intent` out.

- `candidates`: the pull requests a pass plans - the open pull requests of listed, coordinated core repositories in the
  order of their repository and number after a position, and at the start of a cycle those closed or merged within
  `ENDED_WINDOW` (their runs are cancelled once).
- `unstarted`: the open pull requests whose head has a clean Review 1 or the results of a measuring run and no planned
  start of the light checks, which every pass plans first while the review records decide (`start`).
- `read_pull`: the view of one pull request (`events.View`) as the hub's reader keeps it (ADR-1137): the reader folds
  GitHub's deliveries and its reconciliation into `hub.core_pull`, so the row is the reconciled state, and the view is
  never `tied`. `conflict` is GitHub's `conflict` for exactly the current head and base (`mergeable_current`). `fork`
  comes from the hub's own facts of the head (`hub.core_pull_facts`, ADR-1316 P5); without facts of exactly this head
  it is unknown and counts as a fork, so nothing is dispatched or cancelled on a guess. `left` (ADR-1661 section 8)
  is the heads the pull request left in the order the reader recorded them - the old values of its `head` rows of
  `hub.core_pull_change`, the newest `events.LEFT_LIMIT` - so the planner gives a head the branch returns to and
  leaves again, or closes on, a new cancel; `previous_head` is the last of them, the head the pull request left last,
  but only when that move came after the job's first record of the pull request or the job recorded an intent of the
  head left: a head left before the job saw it and never recorded by it gets no cancel, as `events.reconcile` starts a
  new view without one (the reader's and the job's times come from two clocks, so a recorded head always counts).
  Only a pull request whose head changes the reader never recorded takes `previous_head` from the newest intent
  recorded for another head while it was current - every intent but a `ci_cancel`, which a pass records for the head
  it left at the same instant as the new head's intents, so their order would be a guess.
  `cycle` (ADR-1661 section 8) is the number of times the reader saw the pull request reopened (its `reopened` rows
  of `hub.core_pull_change`), so a pull request closed and reopened on the same head is a new open cycle.
- `read_done`: what the hub recorded for the view's head (`plan.Done`). An intent of the mode `shadow` counts as carried
  out when it was recorded, since nothing carries it out; one of the mode `live` (ADR-1661 step 5) once `prflow.live`
  claimed or recorded it, whatever the outcome, at the time of its first row (the claim; one value per intent, however
  many rows its run has), or - when it never ran within `LIVE_WINDOW` - at its record, so the recovery, the fix and the
  question to a person follow a write that did not happen as they follow one that did not help - but not a start
  `prflow.dispatch` carries out (`_marked`): one that surely never left the hub (`stale`, `UNSENT`, or never run within
  `LIVE_WINDOW`) was not carried out and is lost (`plan.Done.lost`), so the next one is planned, and so is one GitHub's
  rate limit refused, a few times (`LIMITED`, `_lost_limited`; a budget of its own, `plan.Done.rate_refused`).
  `dispatched_at` and `rerun_at` are those times of the newest `ci_dispatch`/`ci_recover` and `ci_rerun`, the
  dispatches and `recovered` only of the view's open cycle (the intent's detail `cycle`, `0` for an intent without
  one); the statuses count as recorded, so a write that failed is not planned again for the same head - but a
  `live` one that never reached GitHub, recorded `stale` or expired unrun, is not what the head carries, so its
  explanation is planned again. While the newest one that may have reached GitHub is repeated (`_lost_again`), what
  the head shows is unknown (`status_unknown`), so an earlier explanation that is wanted again is written again.
  `transitions` counts every recorded `ready` and `draft_hold` of the head (the attempt of the next one), but
  `last_transition` is the newest that holds: a `shadow` one, or a `live` one that was claimed - whatever GitHub
  answered, but a failure that passes by itself, which is repeated a few times (`_lost_again`) - or has not run and can
  still run within `LIVE_WINDOW`; a `live` one that never reached GitHub, recorded `stale` or expired unrun, releases
  the transition, so the planner records the next attempt under a new key. The hub records none `live` any more
  (`record_new`); only an earlier version's are.
  `transition_shown`: the reader showed the result of that newest holding `ready` or `draft_hold` of the head - the view
  is a draft after a hold or Ready after a Ready, or the reader recorded that `draft` change after the intent
  (`hub.core_pull_change`), so a held head a bot or app takes out of draft is held back again. `light_seen`: the reader
  keeps a run of a light check of the head (`hub.core_check`): a check run of one of the repository's light workflows
  (`light.runs_of`, by the workflow name the reader keeps) that was not skipped, in any other state. Any other check run
  is none - above all the canceller's skipped `cancel older runs / ... / nothing to run` that lies on every head of
  DFXswiss/agent (ADR-957), which the record's start must never take for a run of the light checks - and so is a commit
  status, the hub's own `agent/hub` among them. A repository whose light workflows `light.RUNS` does not name has no
  known run, so its start is recorded once per head (`plan.record_dispatch`), never held back on a guess.
- `record_new`: the planned intents in a mode (`SHADOW` or `LIVE`), once per key and organization
  (`INSERT ... ON CONFLICT DO NOTHING`); the intents that were new. The planner's `ready` and `draft_hold` are never
  `LIVE`: Ready has one path, `prflow.ready`, and a draft hold is not written (`prflow.live`). A start of the light
  checks marked while the review records decide (`plan.hub_starts`) is always `LIVE`: the hub carries it out itself
  (`prflow.dispatch`).
  While they decide, `read_done` counts only the marked dispatches, and only the unmarked ones while they do not.

Every statement reads or writes one pull request through an index, or at most `limit` candidates; none takes a lock
a request waits for (ADR-1191 section 3). The rows hold metadata only (the migration `20261218175158_pr_flow_intent`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from psycopg import Connection

from agent_hub.coordinator import hubleads, light
from agent_hub.crypto.ids import uuid7

from . import measured, unled
from .events import LEFT_LIMIT, View
from .plan import (
    AGAIN_TRIES,
    CARRIED,
    CI_WAIT_SECONDS,
    LIMITED_TRIES,
    RECORDED,
    RECORDS,
    RECORDS_WRITES,
    TIME_LIMIT,
    TRY,
    Done,
    Intent,
    hub_starts,
    unsent_wait,
    wait_name,
)

FIRST = (UUID(int=0), 0)
"""The position before every pull request."""
ENDED_WINDOW = timedelta(hours=1)
"""How long after its close a pull request is still planned, so its runs are cancelled once."""
KEYS_LIMIT = 500
"""The most keys `read_done` reads for one pull request, its newest: a head gets a few dozen intents at most, and one
with more keeps its newest statuses and transitions, and as many of its newest starts of light checks (`_STARTS`)."""
SHADOW = "shadow"
"""The mode of an intent that stays a record (ADR-1661 step 2)."""
LIVE = "live"
"""The mode of an intent `prflow.live` carries out (ADR-1661 step 5)."""
UNSENT = "refused:unsent_"
"""The start of the outcome of a claimed write that provably never left the hub (`live._carried_out`)."""
AGAIN = "refused:again_"
"""The start of the outcome of a claimed write of `prflow.live` that may have reached GitHub and failed for a reason
that passes by itself (`live._carried_out`): at most `plan.AGAIN_TRIES` in a row are lost (`_lost_again`)."""
LIMITED = "refused:limited_"
"""The start of the outcome of a claimed start of the light checks (`_marked`) that GitHub answered with its rate limit
before it accepted any request of it (`live._carried_out`), with the code of the answer (`limited_github_403`): at most
`plan.LIMITED_TRIES` are lost (`_lost_limited`). A `403` for a missing permission is `refused:github_403`."""
LIVE_WINDOW = timedelta(hours=1)
"""How long after its record `prflow.live` still carries out a `live` intent (`live.LIVE_WINDOW`); one that has not
run by then never runs."""

_OPEN = (
    "SELECT p.repo_id, p.number FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND (p.repo_id, p.number) > (%s, %s)"
    " ORDER BY p.repo_id, p.number LIMIT %s"
)
_ENDED = (
    "SELECT p.repo_id, p.number FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.state <> 'open' AND p.closed_at > %s"
    " AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " ORDER BY p.closed_at, p.repo_id, p.number LIMIT %s"
)
_WAITS = (
    "SELECT p.repo_id, p.number, p.changed_at FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.state = 'open' AND {one}"
    " AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent i WHERE i.repo_id = p.repo_id AND i.number = p.number"
    "   AND i.head_sha = p.head_sha AND i.kind = 'ci_dispatch' AND (i.detail ->> 'records') = 'true')"
)
_UNSTARTED = (
    _WAITS.format(one="p.review1_on_head AND p.review1_result = 'no_defect'")
    + f" UNION {_WAITS.format(one=measured.IS_ONE)} ORDER BY changed_at DESC, repo_id, number LIMIT %s"
)
"""The open pull requests whose head has a clean Review 1, or that a measuring run wrote (`measured`), and no planned
start of the light checks, the newest change first (`unstarted`). Two reads joined, not one with `OR`: the planner
cannot estimate the `OR` and then hashed every recorded start."""
_PULL = (
    "SELECT p.org_id, r.full_name, r.alias, p.head_sha, p.base, p.head, p.state, p.draft, p.labels, p.updated_at,"
    " p.mergeable = 'conflict' AND p.mergeable_current AND p.mergeable_head_sha = p.head_sha,"
    " ARRAY(SELECT c.workflow FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha"
    "   AND c.kind = 'check_run' AND c.conclusion IS DISTINCT FROM 'skipped'),"
    " (SELECT (f.facts->>'fork')::boolean FROM hub.core_pull_facts f"
    "   WHERE f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha),"
    " (SELECT i.head_sha FROM hub.core_pull_intent i WHERE i.repo_id = p.repo_id AND i.number = p.number"
    "   AND i.head_sha <> p.head_sha AND i.kind <> 'ci_cancel' ORDER BY i.recorded_at DESC, i.id DESC LIMIT 1),"
    " (SELECT count(*) FROM hub.core_pull_change c WHERE c.repo_id = p.repo_id AND c.number = p.number"
    "   AND c.kind = 'reopened'),"
    " (SELECT array_agg(h.from_value ORDER BY h.at, h.id) FROM (SELECT c.from_value, c.at, c.id"
    "   FROM hub.core_pull_change c WHERE c.repo_id = p.repo_id AND c.number = p.number AND c.kind = 'head'"
    "   AND c.from_value IS NOT NULL ORDER BY c.at DESC, c.id DESC LIMIT %s) h),"
    " (SELECT c.at FROM hub.core_pull_change c WHERE c.repo_id = p.repo_id AND c.number = p.number"
    "   AND c.kind = 'head' AND c.from_value IS NOT NULL ORDER BY c.at DESC, c.id DESC LIMIT 1),"
    " (SELECT min(i.recorded_at) FROM hub.core_pull_intent i WHERE i.repo_id = p.repo_id AND i.number = p.number),"
    " (SELECT EXISTS (SELECT 1 FROM hub.core_pull_intent i WHERE i.repo_id = p.repo_id AND i.number = p.number"
    "   AND i.head_sha = h.from_value) FROM (SELECT c.from_value FROM hub.core_pull_change c"
    "   WHERE c.repo_id = p.repo_id AND c.number = p.number AND c.kind = 'head' AND c.from_value IS NOT NULL"
    "   ORDER BY c.at DESC, c.id DESC LIMIT 1) h),"
    f" {measured.IS_ONE}, {unled.IS_ONE},"
    # whether the hub leads the pull requests of the workgroup of the responsible task (`Pull.leads`)
    f" coalesce((SELECT {hubleads.on('lt.wg_id')} FROM hub.task lt WHERE lt.id = p.responsible_task), false)"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.repo_id = %s AND p.number = %s AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
)
_SHOWN = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_change c WHERE c.repo_id = %s AND c.number = %s AND c.kind = 'draft'"
    " AND c.at > %s AND c.to_value = %s)"
)
"""The reader recorded the pull request's change to the draft state `to_value` after an instant (`read_done`)."""
_DONE = (
    "SELECT i.key, i.kind, i.head_sha, i.detail, i.recorded_at,"
    " CASE WHEN i.mode = 'shadow' THEN i.recorded_at"
    "   ELSE COALESCE(r.ran_at, CASE WHEN i.recorded_at <= %(expired)s::timestamptz THEN i.recorded_at END) END,"
    " i.mode = 'shadow' OR COALESCE(r.good,"
    "   %(expired)s::timestamptz IS NULL OR i.recorded_at > %(expired)s::timestamptz), i.mode,"
    " COALESCE(r.unsent, false), COALESCE(r.again, false), COALESCE(r.limited, false), COALESCE(r.stale, false)"
    " FROM hub.core_pull_intent i"
    " LEFT JOIN LATERAL (SELECT min(x.ran_at) AS ran_at, bool_or(x.outcome LIKE 'refused:unsent%%') AS unsent,"
    "   bool_or(x.outcome = 'stale') AS stale,"
    "   bool_or(x.outcome LIKE 'refused:again%%') AS again, bool_or(x.outcome LIKE 'refused:limited%%') AS limited,"
    "   bool_or(x.outcome = 'claimed') AND NOT bool_or(x.outcome LIKE 'refused:unsent%%') AS good"
    "   FROM hub.core_pull_intent_run x WHERE x.org_id = i.org_id AND x.key = i.key) r ON true"
    " WHERE i.repo_id = %(repo)s AND i.number = %(number)s AND i.head_sha = ANY(%(heads)s) AND i.org_id = %(org)s"
    " ORDER BY i.recorded_at DESC, i.id DESC LIMIT %(limit)s"
)
"""What the hub recorded for the heads: per intent its time of record, the time it counts as carried out (module
docstring) and whether it holds as a transition - a `shadow` one always, a `live` one once it was claimed (whatever
its outcome but `UNSENT`, which says that nothing left the hub), or while it has not run and can still run; a `stale`
one never holds. A status that does not hold is not what its head carries. Then its mode, whether it provably never left
the hub (`UNSENT`), whether it may have reached GitHub and may be repeated (`AGAIN`, `_lost_again`), whether GitHub's
rate limit refused it (`LIMITED`, `_lost_limited`), and last whether it ended `stale` (`_outdated`)."""
_STARTS = _DONE.replace(
    " ORDER BY i.recorded_at DESC", " AND i.kind IN ('ci_dispatch', 'ci_recover') ORDER BY i.recorded_at DESC"
)
"""`_DONE` of the starts of the light checks alone, read as well once a head has more intents than `KEYS_LIMIT`: a start
the planner no longer saw would be planned under its old key, which the unique key refuses for ever."""
_RECORD = (
    "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (org_id, key) DO NOTHING"
)


@dataclass(frozen=True)
class Pull:
    """One pull request as the job plans it: its organization, the names its repository is listed by, its view and
    whether the reader saw a run of a light check of its head (module docstring, `light_seen`)."""

    org_id: UUID
    repo_id: UUID
    full_name: str
    alias: str | None
    view: View
    light_seen: bool
    measured: bool = False
    """The pull request with the results of a measuring run, at the head the hub wrote (`measured`)."""
    unled: bool = False
    """No open task leads the pull request (`unled`)."""
    leads: bool = False
    """The hub leads the pull requests of the workgroup of the pull request's responsible task
    (`hub.core_pull.responsible_task`, `agent_hub.coordinator.hubleads`). A pull request without a responsible task has
    no workgroup and is not led (decided with the owner's order of 2026-12-28): off, every decision of the flow is the
    one of before the addendum "The hub leads every pull request" of ADR-1417."""


def candidates(
    connection: Connection[Any], limit: int, now: datetime, after: tuple[UUID, int] = FIRST
) -> tuple[list[tuple[UUID, int]], list[tuple[UUID, int]]]:
    """At most `limit` open pull requests after `after` (the pass's position follows them), and - when the pass starts
    a cycle (`after` is `FIRST`) - at most `limit` closed or merged within `ENDED_WINDOW` (module docstring). Two
    statements, each on a partial index of its own (`core_pull_open_number` and `core_pull_ended`)."""
    rows = connection.execute(_OPEN, (after[0], after[1], limit)).fetchall()
    found = [(cast(UUID, row[0]), int(row[1])) for row in rows]
    ended: list[tuple[UUID, int]] = []
    if after == FIRST:
        rows = connection.execute(_ENDED, (now - ENDED_WINDOW, limit)).fetchall()
        ended = [(cast(UUID, row[0]), int(row[1])) for row in rows]
    return found, ended


def unstarted(connection: Connection[Any], limit: int) -> list[tuple[UUID, int]]:
    """At most `limit` open pull requests whose head has a clean Review 1 or the results of a measuring run and no
    planned start of the light checks while the records decide (`_UNSTARTED`): every pass plans them, so a start never
    waits for the position of a cycle."""
    return [(cast(UUID, row[0]), int(row[1])) for row in connection.execute(_UNSTARTED, (limit,)).fetchall()]


def _previous(left: tuple[str, ...], row: Sequence[Any]) -> str | None:
    """The head the view left last (module docstring): the reader's newest head change, when the move came after the
    job's first record of the pull request or the job recorded an intent of the head left - a head left before the job
    saw it and never recorded by it gets no cancel, as `events.reconcile` starts a new view without one; the reader's
    and the job's times come from two clocks, so a recorded head always counts. The newest intent of another head only
    for a pull request whose head changes the reader never recorded."""
    intended, moved_at, first_seen, recorded = row[13], row[16], row[17], row[18]
    if not left:
        return None if intended is None else str(intended)
    after = moved_at is not None and first_seen is not None and moved_at > first_seen
    return left[-1] if after or recorded else None


def read_pull(connection: Connection[Any], repo_id: UUID, number: int) -> Pull | None:
    """The pull request (module docstring), None when its repository is no longer listed or coordinated."""
    row = connection.execute(_PULL, (LEFT_LIMIT, repo_id, number)).fetchone()
    if row is None:
        return None
    fork = True if row[12] is None else bool(row[12])
    left = tuple(str(head) for head in row[15] or ())
    previous = _previous(left, row)
    view = View(
        repo=str(row[1]),
        number=number,
        head_sha=str(row[3]),
        base=str(row[4]),
        head_ref=str(row[5]),
        state=str(row[6]),
        draft=bool(row[7]),
        fork=fork,
        labels=tuple(row[8] or ()),
        at=row[9],
        previous_head=previous,
        conflict=bool(row[10]),
        cycle=int(row[14]),
        left=left,
    )
    # the workflows of the head's check runs that were not skipped; only a light workflow's is a run of the light checks
    light_seen = not frozenset(light.runs_of(view.repo)).isdisjoint(row[11])
    found = (bool(row[19]), bool(row[20]), bool(row[21]))
    return Pull(cast(UUID, row[0]), repo_id, str(row[1]), row[2], view, light_seen, *found)


def _shown(connection: Connection[Any], pull: Pull, last: Any) -> bool:
    """The reader showed the result of the transition `last` (a row of `_DONE`) after it was recorded (module
    docstring, `read_done`)."""
    draft = last[1] == "draft_hold"
    if pull.view.draft == draft:
        return True
    found = connection.execute(_SHOWN, (pull.repo_id, pull.view.number, last[4], "true" if draft else "false"))
    row = found.fetchone()
    return bool(row is not None and row[0])


def _marked(row: Any) -> bool:
    """The row of `_DONE` is a start of the light checks `prflow.dispatch` carries out (`plan.hub_starts`)."""
    return bool(row[7] == LIVE and row[1] in RECORDS_WRITES and row[3].get(RECORDS) == "true")


def _outdated(row: Any) -> bool:
    """The row of `_DONE` is a start of the light checks that ended `stale`: the check before its claim refused it, so
    it never left the hub. The second start after a time limit is none: once its attempts are used up the red head is
    fixed (`plan._restarted`)."""
    return bool(_marked(row) and row[11] and row[3].get("reason") != TIME_LIMIT)


def _carried(row: Any) -> bool:
    """The row of `_DONE` is a write of `prflow.live`; the start of the light checks `prflow.dispatch` carries out is
    none."""
    return bool(row[7] == LIVE and row[1] in CARRIED and row[3].get(RECORDS) != "true")


def _lost_again(rows: Sequence[Any]) -> frozenset[str]:
    """The keys of the writes of `prflow.live` among the rows of `_DONE`, oldest first, that ended `AGAIN` and get
    another attempt: of each head and kind at most `AGAIN_TRIES` in a row; the one after them is spent like any other
    refusal, and it or a write that was carried out starts the count anew."""
    tried: dict[tuple[str, str], int] = {}
    lost: set[str] = set()
    for row in rows:
        if not _carried(row):
            continue
        place = (str(row[2]), str(row[1]))
        if row[9] and tried.get(place, 0) < AGAIN_TRIES:
            tried[place] = tried.get(place, 0) + 1
            lost.add(str(row[0]))
        elif row[6]:  # carried out, or the attempt after the last one that is repeated
            tried.pop(place, None)
    return frozenset(lost)


def _lost_limited(rows: Sequence[Any]) -> dict[str, int]:
    """The keys of the marked starts among the rows of `_DONE`, oldest first, that GitHub's rate limit refused and that
    are repeated, each with its number in the budget: the first `LIMITED_TRIES` of each head, open cycle and reason, a
    dispatch and its recovery counted together; every later one is spent like any other refusal."""
    tried: dict[tuple[str, str, str], int] = {}
    lost: dict[str, int] = {}
    for row in rows:
        if not (_marked(row) and row[10]):
            continue
        place = (str(row[2]), str(row[3].get("cycle", "0")), str(row[3].get("reason", "")))
        tried[place] = tried.get(place, 0) + 1
        if tried[place] <= LIMITED_TRIES:
            lost[str(row[0])] = tried[place]
    return lost


def _waits(rows: Sequence[Any], again: frozenset[str], limited: Mapping[str, int]) -> dict[tuple[str, str], datetime]:
    """`plan.Done.waits` of the rows of `_DONE`, oldest first: for each head and kind whose newest write of
    `prflow.live` never left the hub or is repeated (`again`), how long the next one waits after it
    (`plan.unsent_wait`); a start `prflow.dispatch` carries out (`_marked`) under a name of its own
    (`plan.wait_name`). After one the rate limit refused (`_lost_limited`) the wait is at least that of its number in
    the budget: a start of another kind or outcome before it does not begin the waits anew. After one that ended `stale`
    (`_outdated`) the wait is that of the failure before it, so the first is followed at once."""
    failed: dict[tuple[str, str], int] = {}
    found: dict[tuple[str, str], datetime] = {}
    for row in rows:
        if not (_carried(row) or _marked(row)):
            continue
        place = (str(row[2]), wait_name(str(row[1]), marked=_marked(row)))
        if row[8] or str(row[0]) in again:
            failed[place] = failed.get(place, 0) + 1
            count = max(failed[place], limited.get(str(row[0]), 0)) - _outdated(row)
            found[place] = row[5] + (unsent_wait(count) if count else timedelta(0))
        else:
            failed.pop(place, None)
            found.pop(place, None)
    return found


def _base_merge(connection: Connection[Any], pull: Pull, started: datetime | None, now: datetime | None) -> bool:
    """`plan.Done.base_merge`, asked only where it decides something: in a repository whose retries are a person's, of a
    head whose start of `started` was not recovered (None else) and brought no run within the planner's wait. So no
    other pull request costs a statement."""
    from agent_hub.merging import basetake  # noqa: PLC0415 - the merging area imports this one

    if started is None or now is None or pull.light_seen or not light.manual_retry(pull.view.repo):
        return False
    if now - started < timedelta(seconds=CI_WAIT_SECONDS):
        return False
    return basetake.made(connection, pull.repo_id, pull.view.number, pull.view.head_sha)


def read_done(
    connection: Connection[Any],
    pull: Pull,
    now: datetime | None = None,
    *,
    records: bool = False,
    leads: bool = False,
    live: bool = False,
) -> Done:
    """What the hub recorded for the head and the head it left (module docstring); without `now` a `live` intent that
    has not run counts as not carried out. `records` (switch `records_decide`): the dispatches and the recovery count
    only with the mark `plan.RECORDS`, off only without it, so the start before the switch and after it never stand for
    each other (`plan.hub_starts`). `leads` (`Pull.leads`) is passed on (`plan.Done.leads`); the second
    start of a run that only its time limit ended is no recovery and has its own time (`plan.Done.restarted_at`).
    `live`: the pass records for the hub's writer (`plan.Done.live`): a `shadow` record of a write `prflow.live` carries
    out (`plan.CARRIED`) was never written, so it stands for nothing - its key is another one (`plan.standing_key`) -
    and the lost writes are named (`plan.Done.lost`), with those that never left the hub (`plan.Done.unsent`, a start
    of the light checks that ended `stale` among them, `_outdated`) and those
    that may have reached GitHub and are repeated (`_lost_again`): such a dispatch or recovery of the light checks
    starts no wait for its run, unlike one `prflow.dispatch` carries out (`records`); the shadow `ready` and
    `draft_hold`, which are only ever records, count as before, and `transitions` counts every row, so an attempt's
    number is never used twice."""
    view = pull.view
    expired = None if now is None else now - LIVE_WINDOW
    heads = [view.head_sha] if view.previous_head is None else [view.head_sha, view.previous_head]
    params = {
        "expired": expired,
        "repo": pull.repo_id,
        "number": view.number,
        "heads": heads,
        "org": pull.org_id,
        "limit": KEYS_LIMIT,
    }
    # the newest `KEYS_LIMIT` rows, read newest first and taken oldest first, so a head with more intents never loses
    # its newest statuses and transitions
    rows = connection.execute(_DONE, params).fetchall()[::-1]
    cut = len(rows) == KEYS_LIMIT
    if cut:  # the starts beyond them are all older
        seen = {row[0] for row in rows}
        rows = [row for row in connection.execute(_STARTS, params).fetchall()[::-1] if row[0] not in seen] + rows
    rows = [(*row[:8], True, *row[9:]) if _outdated(row) else row for row in rows]
    limited = _lost_limited(rows)
    again = frozenset(limited) | (_lost_again(rows) if live else frozenset())
    rows = [(*row[:6], False, *row[7:]) if str(row[0]) in again else row for row in rows]
    keys = frozenset(str(row[0]) for row in rows)
    every = [row for row in rows if row[2] == view.head_sha]
    own = [row for row in every if not (live and row[7] == SHADOW and row[1] in CARRIED)]
    cycle = str(view.cycle)
    ci = [
        row
        for row in own
        if row[1] in ("ci_dispatch", "ci_recover")
        and str(row[3].get("cycle", "0")) == cycle
        and (row[3].get(RECORDS) == "true") == records
        and not (live and not records and (row[8] or str(row[0]) in again))
        and (row[6] or not _marked(row))  # a marked start that never left the hub or is repeated was not carried out
    ]
    restarts = [row for row in ci if row[1] == "ci_recover" and row[3].get("reason") == TIME_LIMIT]
    dispatched = sorted(row[5] for row in ci if row[5] is not None)
    reruns = sorted(row[5] for row in own if row[1] == "ci_rerun" and row[5] is not None and (row[6] or not live))
    transitions = [row for row in own if row[1] in ("ready", "draft_hold")]
    holding = [row for row in transitions if row[6]]
    statuses = [row for row in own if row[1] == "status"]
    carried = [row[3] for row in statuses if row[6]]
    status = carried[-1].get("description") if carried else None
    reached = [str(row[0]) in again for row in statuses if row[6] or str(row[0]) in again]
    last = holding[-1] if holding else None
    recovered = any(row[1] == "ci_recover" and row[5] is not None and row not in restarts for row in ci)
    started = dispatched[-1] if records and dispatched and not recovered else None
    return Done(
        keys=keys,
        dispatched_at=dispatched[-1] if dispatched else None,
        recovered=recovered,
        light_seen=pull.light_seen,
        rerun_at=reruns[-1] if reruns else None,
        transitions=sum(1 for row in every if row[1] in ("ready", "draft_hold")),
        last_transition=None if last is None else "ready" if last[1] == "ready" else "draft_hold",
        transition_shown=last is not None and _shown(connection, pull, last),
        status=None if status is None else str(status),
        status_unknown=bool(reached) and reached[-1],
        status_writes=len(statuses),
        records=records,
        leads=leads,
        live=live,
        lost=frozenset(str(row[0]) for row in rows if (live or _marked(row)) and not row[6]),
        unsent=frozenset(str(row[0]) for row in rows if (live or _marked(row)) and row[8]),
        rate_refused=frozenset(limited),
        tried=tuple(sorted({int(row[3][TRY]) for row in rows if TRY in row[3]})),
        cut=cut,
        waits=_waits(rows if live else [row for row in rows if _marked(row)], again, limited),
        # unsent, outdated or expired: GitHub has none of them; a repeated one (`again`) may have reached it
        status_unsent=sum(1 for row in statuses if live and not row[6] and str(row[0]) not in again),
        restarted_at=max((row[5] for row in restarts if row[5] is not None), default=None),
        base_merge=_base_merge(connection, pull, started, now),
    )


def _mode_of(intent: Intent, mode: str) -> str:
    """The mode an intent is recorded in when the caller records in `mode` (`record_new`)."""
    if hub_starts(intent):
        return LIVE
    return SHADOW if intent.kind in RECORDED and mode == LIVE else mode


def record_new(
    connection: Connection[Any], pull: Pull, intents: Sequence[Intent], now: datetime, mode: str = SHADOW
) -> list[Intent]:
    """The intents in `mode`, each once per key (module docstring); those that were new, in their order. A start of the
    light checks the hub carries out itself while the records decide (`plan.hub_starts`) is recorded `LIVE` whatever
    `mode` is, so `prflow.dispatch` carries it out; the planner's `ready` and `draft_hold` (`plan.RECORDED`) are
    recorded `SHADOW` instead of `LIVE`: `prflow.ready` alone writes a Ready, and nothing writes a draft hold; every
    other intent keeps `mode`."""
    added: list[Intent] = []
    for intent in intents:
        cursor = connection.execute(
            _RECORD,
            (
                uuid7(),
                pull.org_id,
                pull.repo_id,
                pull.view.number,
                intent.head_sha,
                intent.kind,
                intent.key,
                _mode_of(intent, mode),
                json.dumps(dict(intent.detail), sort_keys=True),
                now,
            ),
        )
        if cursor.rowcount:
            added.append(intent)
    return added
