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
6. the decision's own condition (`tree.HOLD`), also where its assessment failed;
7. the hub's merge executor cannot merge for the organization (`agent_hub.merging.policy`): last, so a condition of the
   pull request itself is named before it.

The job judges no pull request: it reads the stored decision and what can end it. A pass reads the open pull requests in
pages of `PAGE` by the index `core_pull_open_number` and writes only the rows whose hold changed, each in a transaction
of its own by its key, and only while its head and its `changed_at` are the ones it read. A row another writer holds is
left to the next pass, so the job never waits for a lock, never holds two, and a request never waits for it longer than
for one such write. After the commits it tells the browsers of the organizations (frame `pulls`).

It begins at once after the events that change its answer (`wake`): a changed decision (`evaluation.decide` and the
merge executor), a change of the merge freeze and what an event of GitHub or a review record announced
(`agent_hub.pulls.told.announce`). The age of the facts has no event: a pass that finds facts that end before the next
one orders that pass for exactly then. The interval is the safety net for the rest, such as the executor's loss of its
token.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.db.pool import transaction
from agent_hub.evaluation import decide
from agent_hub.features import RECORDS_DECIDE
from agent_hub.jobs import wake
from agent_hub.mergepolicy import engine, tree
from agent_hub.merging import policy
from agent_hub.openpulls import noted
from agent_hub.pulls import frames, overview, review_source

Connection = psycopg.Connection[Any]
JOB = review_source.HOLD_JOB
INTERVAL_SECONDS = 5.0
PAGE = 500
"""The open pull requests one statement of a pass reads."""
AFTER_SECONDS = 0.05
"""How long after the last moment of its facts the pass for a decision begins (`_again`)."""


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
    " AND coalesce(c.conclusion, '') NOT IN ('success', 'neutral', 'skipped'))"
)
"""A check of GitHub's merge commit that did not pass and is newer than the facts of the decision, which moves no
`changed_at` (`agent_hub.merging.conditions`, `_merge_check_changed`)."""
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
    " THEN CASE WHEN d.facts_built_at IS NULL THEN "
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
    "UPDATE hub.core_pull p SET decision_hold = %(hold)s FROM (SELECT o.id FROM hub.core_pull o WHERE o.id = %(id)s"
    " AND o.state = 'open' AND o.head_sha = %(head)s AND o.changed_at IS NOT DISTINCT FROM %(changed)s"
    " FOR NO KEY UPDATE SKIP LOCKED) x WHERE p.id = x.id"
)
"""The hold of one pull request while it is still the one the pass read; none that another transaction writes now."""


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


def write(connection: Connection, item: Changed) -> bool:
    """Store the hold of one pull request (`WRITE`); whether it was still the one the pass read."""
    hold = None if item.hold is None else Jsonb(item.hold)
    values = {"id": item.id, "head": item.head, "changed": item.changed_at, "hold": hold}
    return connection.execute(WRITE, values).rowcount == 1


def _again(built: Sequence[datetime], now: datetime) -> float | None:
    """The seconds until the first facts of `built` that count now count no longer, None when the next pass comes
    before that anyway."""
    left = [review_source.FACTS_MAX_AGE_S - (now - at).total_seconds() for at in built]
    first = min((seconds for seconds in left if seconds >= 0), default=None)
    return None if first is None or first >= INTERVAL_SECONDS else first + AFTER_SECONDS


def run_job(context: Any) -> int:
    """One pass of the job (module docstring); the number of pull requests whose hold it changed. The status of their
    resting tasks rests on it as well and follows each page (`agent_hub.openpulls.noted`)."""
    now = context.clock()
    params = asked(of_hub(context), now)
    after = decide.FIRST
    orgs: set[UUID] = set()
    built: list[datetime] = []
    count = 0
    while True:
        with transaction(context.pool) as connection:
            connection.execute(overview.NO_JIT)
            changed, last, times = page(connection, params, after)
        built += times
        stored: list[tuple[UUID, int]] = []
        for item in changed:
            with transaction(context.pool) as connection:
                written = write(connection, item)
            if written:
                orgs.add(item.org)
                stored.append(item.key)
        noted.note_pulls(stored)
        count += len(stored)
        if last is None:
            break
        after = (last[2], last[3])
    frames.send(orgs)
    wait = _again(built, now)
    if wait is not None:
        wake(JOB, after=wait)
    return count
