"""What holds the merge of every open pull request of a core repository, stored before a page asks (KONZEPT E-101,
ADR-1869 section 7): the job `evaluation.hold`.

`hub.core_pull.decision_hold` is the entry of the tree of the merge conditions (`agent_hub.mergepolicy.tree`) that holds
the hub's merge of the pull request now, null while nothing does. The database itself says that a new head is not judged
and that a changed row is read again, in the statement that writes the row, and derives from it what the pages answer
(`merge_hold`, `shown_merge_ready`, `shown_class`; trigger `core_pull_merge_state`, migration
`20261231145500_core_pull_merge_state`). This job writes everything no write of the row says. The first that holds:

1. a review of the row is held only by the source the switch `records_decide` does not count
   (`agent_hub.pulls.review_source.hidden`): the reader reads it again;
2. the repository is not one the hub merges in (`coordinated`): nothing of the hub holds a pull request there;
3. the organization's merges are frozen (`hub.merge_freeze`), whatever the stored decision knew of it;
4. a hub-wide gate is closed (`agent_hub.evaluation.decide.gates`);
5. the stored decision (`hub.core_pull_decision`) does not judge the present: it is of another head, of an earlier state
   of the row or of another merge policy, its facts are older than `review_source.FACTS_MAX_AGE_S`, a check of GitHub's
   merge commit that did not pass is newer than they are, or it names a freeze or a gate that is over. That holds for
   every verdict, so an old decision names no blocker of before;
6. a decision that lets the pull request merge rests on facts that can no longer decide, since their last build failed
   or the hub cannot read the repository (`REBUILT`, as `agent_hub.evaluation.decide` marks its view then);
7. the decision's own condition (`tree.HOLD`), also where its assessment failed;
8. the hub's merge executor cannot merge for the organization (`agent_hub.merging.policy`): last, so a condition of the
   pull request itself is named before it.

The job judges no pull request: it reads the stored decision and what can end it. A pass reads the open pull requests in
pages of `PAGE` by the index `core_pull_open_number` and writes only the rows whose hold changed, `WRITE_ROWS` of them
per transaction, each only while its head and its `changed_at` are the ones it read. A row another writer holds is
skipped, so the job never waits for a lock, whatever rows it holds itself, and a request waits for it no longer than for
one such statement. After each of these commits the status of the tasks, the browsers of the organizations (frame
`pulls`) and the list of every open pull request (`agent_hub.coordinator.nextstore.changed`) follow, so no page waits
for the end of the pass.

It begins at once after the events that change its answer (`wake`): a changed decision (`evaluation.decide`,
`openpulls.step` and the merge executor), a change of the merge freeze, of the repositories the hub merges in
(`agent_hub.pulls.sync`) and of what the executor may write (`agent_hub.dfx_app.provider`), and what an event of GitHub
or a review record announced or outdated (`agent_hub.pulls.told`). Two things have no event of their own, so the pass
orders the one that follows: the age of the facts, for the moment the next ones end, at once where that moment passed
while it read them (`_order`), and a row it skipped, `RETRY_SECONDS` later. The interval is only the safety net: what a
pass finds that the timer alone began is logged as a defect of the event path right after the commit that repairs it
(`LOST`, KONZEPT E-105), whatever wakes the job in between: a row such a pass found and could not store is remembered
by its pull request until the pass that stores it (`_Watch.found`).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.db.pool import transaction
from agent_hub.evaluation import decide
from agent_hub.features import RECORDS_DECIDE
from agent_hub.jobs import wake, wakes
from agent_hub.mergepolicy import engine, tree
from agent_hub.merging import policy
from agent_hub.openpulls import noted
from agent_hub.pulls import frames, leftovers, overview, review_source

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.evaluation")
JOB = review_source.HOLD_JOB
INTERVAL_SECONDS = 5.0
SPACING_SECONDS = 0.25
"""The least time between the beginnings of two passes: a burst of events is one pass, and the first one after a quiet
time still begins at once (`agent_hub.jobs.Job.spacing_seconds`)."""
PAGE = 500
"""The open pull requests one statement of a pass reads."""
WRITE_ROWS = 50
"""The most rows one statement of a pass writes, and so the most locks it holds at once."""
AFTER_SECONDS = 0.05
"""How long after the last moment of its facts the pass for a decision begins (`_order`)."""
AHEAD_SECONDS = 2 * INTERVAL_SECONDS
"""How far ahead a pass orders the one for the end of some facts: later ends are left to the passes before them."""
RETRY_SECONDS = 0.1
"""When the pass for a row another writer held follows: such a writer holds it for one short transaction."""


def _entry(kind: LiteralString, code: LiteralString) -> LiteralString:
    """An entry of the tree the stored decision does not name itself, as the statement writes it."""
    return (
        "jsonb_build_object('kind', '" + kind + "', 'found',"
        " jsonb_build_object('code', '" + code + "', 'values', '{}'::jsonb))"
    )


UNJUDGED = _entry("same_commit", "new_commit")
"""The hub has not judged this head yet."""
UNREAD = _entry("fresh_facts", "facts_waiting")
"""The hub reads the pull request again: it changed after the decision, or the decision's facts count no longer."""
OTHER_POLICY = _entry("same_policy", "policy_changed")
FAILED = _entry("assessor", "assessor_failed")
"""The assessment of this head failed (`decide.FAILED`), so no rule is kept."""
FROZEN = _entry("no_freeze", "frozen")
NO_EXECUTOR = _entry("assessor", "executor_unavailable")

MERGE_CHECK: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.core_check c WHERE c.repo_id = f.repo_id AND c.head_sha = f.merge_sha"
    " AND f.merge_sha <> p.head_sha AND c.kind IN ('check_run', 'status') AND c.read_at > d.facts_built_at"
    " AND coalesce(c.conclusion, '') NOT IN ('success', 'neutral', 'skipped')"
    " AND NOT (c.kind = 'status' AND jsonb_typeof(f.facts -> '"
    + leftovers.KEY
    + "') = 'array' AND jsonb_exists(f.facts -> '"
    + leftovers.KEY
    + "', c.name) IS TRUE))"
)
"""A check of GitHub's merge commit that did not pass and is newer than the facts of the decision, which moves no
`changed_at` (`agent_hub.merging.conditions`, `_merge_check_changed`). The status an earlier CI controller left of a
heavy check is none (`agent_hub.pulls.leftovers`), a check run of its name is one, as there."""
REBUILT: LiteralString = (
    "(f.repo_id IS NOT NULL AND (f.facts IS NULL OR f.failure IS NOT NULL))"
    " OR r.reader IN ('throttled', 'not_configured') OR r.read_error IS NOT NULL"
    " OR (r.read_failure IS NOT NULL AND r.read_failure <> 'rate_limited')"
)
"""The facts of the head can no longer decide, although the decision on them is still the stored one: their last build
failed, or the hub cannot read the repository. The same words as `decide._STALE`; what that one says of the age and the
newest change of the row, the cases before this one say."""
_HOLD: LiteralString = (
    "CASE WHEN h.review1_hidden OR h.review2_hidden THEN "
    + UNREAD
    + " WHEN r.coordinated IS NOT TRUE THEN NULL WHEN z.frozen THEN "
    + FROZEN
    + " WHEN %(gate)s::jsonb IS NOT NULL THEN %(gate)s::jsonb"
    " WHEN d.head_sha IS DISTINCT FROM p.head_sha THEN "
    + UNJUDGED
    + " WHEN d.source_changed_at IS DISTINCT FROM p.changed_at OR d.blockers && %(over)s::text[] THEN "
    + UNREAD
    + " WHEN d.rule_version IS DISTINCT FROM %(version)s THEN "
    + OTHER_POLICY
    + " WHEN d.facts_built_at < %(now)s::timestamptz - make_interval(secs => %(age)s) OR "
    + MERGE_CHECK
    + " THEN "
    + UNREAD
    + " WHEN d.verdict IN ('merge', 'person') AND cardinality(d.blockers) = 0 AND d.assessed_sha = p.head_sha"
    " THEN CASE WHEN d.facts_built_at IS NULL OR "
    + REBUILT
    + " THEN "
    + UNREAD
    + " WHEN NOT %(executor)s::boolean OR p.org_id <> ALL(coalesce(%(orgs)s::uuid[], ARRAY[p.org_id])) THEN "
    + NO_EXECUTOR
    + " END WHEN 'assessment_failed' = ANY(d.blockers) THEN "
    + FAILED
    + " ELSE coalesce(d.rules -> 'hold', "
    + UNJUDGED
    + ") END"
)
"""The hold of `p` (module docstring)."""
READ: LiteralString = (
    "SELECT x.id, x.org_id, x.repo_id, x.number, x.head_sha, x.changed_at, x.hold,"
    " x.hold IS DISTINCT FROM x.decision_hold, x.facts_built_at FROM (SELECT p.id, p.org_id, p.repo_id, p.number,"
    " p.head_sha, p.changed_at, p.decision_hold, d.facts_built_at, "
    + _HOLD
    + " AS hold FROM (SELECT o.* FROM hub.core_pull o WHERE o.state = 'open'"
    " AND (o.repo_id, o.number) > (%(repo)s, %(number)s) ORDER BY o.repo_id, o.number LIMIT %(limit)s) p"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_decision d ON d.repo_id = p.repo_id AND d.number = p.number"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha"
    " AND f.base_ref = p.base LEFT JOIN hub.merge_freeze z ON z.org_id = p.org_id"
    + review_source.join_once()
    + ") x ORDER BY x.repo_id, x.number"
)
"""One page of the open pull requests after a place, each with its hold and whether that is another one than the stored
one."""
WRITE: LiteralString = (
    "UPDATE hub.core_pull p SET decision_hold = x.hold FROM (SELECT o.id, v.hold"
    " FROM unnest(%(ids)s::uuid[], %(heads)s::text[], %(changed)s::timestamptz[], %(holds)s::jsonb[])"
    " AS v(id, head, changed, hold) JOIN hub.core_pull o ON o.id = v.id WHERE o.id = ANY(%(ids)s::uuid[])"
    " AND o.state = 'open' AND o.head_sha = v.head AND o.changed_at IS NOT DISTINCT FROM v.changed"
    " FOR NO KEY UPDATE OF o SKIP LOCKED) x WHERE p.id = x.id RETURNING p.id"
)
"""The holds of some pull requests, each while it is still the one the pass read; none that another transaction writes
now. It waits for nobody, so the rows it holds can be part of no deadlock."""


@dataclass(frozen=True)
class Hub:
    """What of this hub can hold every merge, from its memory."""

    records: bool
    """The switch `records_decide` (`review_source.params`)."""
    gates: tuple[str, ...] = ()
    """The closed gates (`decide.gates`)."""
    executor: bool = True
    """The hub hands merges to its executor (`policy.hands_over`)."""
    orgs: Collection[str] | None = None
    """The organizations it can merge for (`policy.hand_over_orgs`), None for every one."""


@dataclass(frozen=True)
class Changed:
    """One pull request whose hold is another one than the stored one."""

    id: UUID
    org: UUID
    key: tuple[UUID, int]
    head: str
    changed_at: datetime | None
    hold: dict[str, Any] | None


def of_hub(context: Any) -> Hub:
    """What of the running hub can hold a merge now."""
    switches = context.config.features
    return Hub(
        records=switches.enabled(RECORDS_DECIDE),
        gates=decide.gates(switches),
        executor=policy.hands_over(),
        orgs=policy.hand_over_orgs(),
    )


def asked(hub: Hub, now: datetime) -> dict[str, Any]:
    """The parameters of `READ` that are the same for every page. The gate is named by the tree's own words, which say
    the same of every pull request."""
    gate = tree.held({"head": "", "base": "develop"}, hub.gates, base="develop", now=now)
    return {
        **review_source.params(hub.records),
        "now": now,
        "age": review_source.FACTS_MAX_AGE_S,
        "version": engine.VERSION,
        "gate": None if gate is None else Jsonb(gate),
        # what a decision can still name although it is over: the statement asks this only where none of it holds
        "over": sorted(decide.GATES),
        "executor": hub.executor,
        "orgs": None if hub.orgs is None else [UUID(org) for org in hub.orgs],
        "limit": PAGE,
    }


def page(
    connection: Connection, params: dict[str, Any], after: tuple[UUID, int]
) -> tuple[list[Changed], Sequence[Any] | None, list[datetime]]:
    """One page of `READ` after a place: the pull requests whose hold changed, the last row of a full page and the times
    of the facts behind the holds."""
    rows = connection.execute(READ, {**params, "repo": after[0], "number": after[1]}).fetchall()
    found = [Changed(row[0], row[1], (row[2], int(row[3])), row[4], row[5], row[6]) for row in rows if row[7]]
    return found, rows[-1] if len(rows) == PAGE else None, [row[8] for row in rows if row[8] is not None]


def write(connection: Connection, items: Sequence[Changed]) -> list[Changed]:
    """Store the holds of these pull requests (`WRITE`); those that were still the ones the pass read and that no other
    transaction held."""
    values = {
        "ids": [item.id for item in items],
        "heads": [item.head for item in items],
        "changed": [item.changed_at for item in items],
        "holds": [None if item.hold is None else Jsonb(item.hold) for item in items],
    }
    done = {row[0] for row in connection.execute(WRITE, values).fetchall()}
    return [item for item in items if item.id in done]


@dataclass
class _Watch:
    """What the job knows of how its passes began, in the process alone: the runner counts every wake
    (`agent_hub.jobs.wakes`), those of the events and those the job orders itself."""

    started: bool = False
    """Whether a pass of this process ran: its first one finds what happened while no process listened."""
    own: int = 0
    """The wakes the job ordered itself (`_order`, a skipped row)."""
    seen: int = 0
    """The wakes of the events before the newest pass began."""
    ends: datetime | None = None
    """The end of some facts a pass is ordered for."""
    owed: bool = False
    """The pass that comes next has the cause of an event already: the one before skipped a row, or it failed."""
    found: set[tuple[UUID, int]] = field(default_factory=set)
    """The pull requests whose changed hold a timed pass found and no pass has stored yet: the pass that stores one
    logs it, also when an event of something else began that pass."""


WATCH = _Watch()
LOST = (
    "evaluation.hold repo=%s number=%d and %d more changed by the timed pass: no event that changed what holds the"
    " merge had woken the job (a defect of the event path)"
)
"""The log line of what only the timed pass found, written with each batch of the repair: a later wake says nothing of
what it was for, so it can excuse none."""


def _timed(now: datetime) -> bool:
    """Whether the timer alone begins this pass: no event woke the job since the pass before began, and that one
    ordered none that is due and skipped nothing an event had announced."""
    told = wakes(JOB) - WATCH.own
    event = told != WATCH.seen
    ended = WATCH.ends is not None and WATCH.ends <= now
    timed = WATCH.started and not event and not ended and not WATCH.owed
    WATCH.started, WATCH.seen = True, told
    if ended:
        WATCH.ends = None
    return timed


def _wake(after: float) -> None:
    """Order a pass of the job itself."""
    WATCH.own += 1
    wake(JOB, after=after)


def _order(built: Sequence[datetime], read: datetime, now: datetime) -> None:
    """Order the pass for the moment the first facts of `built` that counted for the page, by its time `read`, count no
    longer: right after the page that read them and by the present time `now`, so neither the writes of the pass nor its
    other pages delay it. Where that moment passed while the page was read, the page took them for valid and the pass
    follows at once. None where a pass is ordered for that moment or an earlier one already, and none for one further
    ahead than `AHEAD_SECONDS`, before which another pass reads the same facts."""
    valid = timedelta(seconds=review_source.FACTS_MAX_AGE_S)
    ends = min((at + valid for at in built if at + valid >= read), default=None)
    if ends is None or ends - now > timedelta(seconds=AHEAD_SECONDS):
        return
    if WATCH.ends is None or ends < WATCH.ends:
        WATCH.ends = ends
        _wake(max(0.0, (ends - now).total_seconds() + AFTER_SECONDS))


def _tell(stored: Sequence[Changed]) -> None:
    """After the commit: the status of the resting tasks (`agent_hub.openpulls.noted`), the pages of the organizations,
    the counts of the repositories (`agent_hub.pulls.counts`) and the stored list of every open pull request, whose rows
    say what holds the merge as well, whatever the guard of open pull requests does with them and also while their task
    works."""
    from agent_hub.coordinator import nextstore  # noqa: PLC0415 - the coordinator imports this area

    noted.note_pulls([item.key for item in stored])
    frames.send({item.org for item in stored})
    wake(frames.COUNTS)
    nextstore.changed({item.id: item.org for item in stored})


def run_job(context: Any) -> int:
    """One pass of the job (module docstring); the number of pull requests whose hold it changed."""
    timed = _timed(context.clock())
    WATCH.owed = not timed  # until this pass ended: one that fails leaves its cause to the next
    hub = of_hub(context)
    after = decide.FIRST
    stored = 0
    left: set[tuple[UUID, int]] = set()
    while True:
        now = context.clock()
        with transaction(context.pool) as connection:
            connection.execute(overview.NO_JIT)
            changed, last, times = page(connection, asked(hub, now), after)
        _order(times, now, context.clock())
        if timed:
            WATCH.found.update(item.key for item in changed)
        for start in range(0, len(changed), WRITE_ROWS):
            items = changed[start : start + WRITE_ROWS]
            with transaction(context.pool) as connection:
                written = write(connection, items)
            keys = {item.key for item in written}
            lost = [key for key in sorted(keys) if key in WATCH.found]
            if lost:
                LOG.warning(LOST, *lost[0], len(lost) - 1)
            WATCH.found -= keys
            left.update(item.key for item in items if item.key not in keys)
            if written:
                _tell(written)
                stored += len(written)
        if last is None:
            break
        after = (last[2], last[3])
    WATCH.found &= left  # the others were stored, or their hold is the stored one again: nothing is left to repair
    WATCH.owed = bool(left) and not timed
    if left:
        _wake(RETRY_SECONDS)  # what the writer that held the row changed, or what it kept from being stored
    return stored
