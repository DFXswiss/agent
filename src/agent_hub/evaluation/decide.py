"""The stored decision of every open pull request of a core repository (KONZEPT E-93 points 4 to 6, ADR-1869 part 1).

While the switch `e93_agent_db_authority` is on, every `INTERVAL_SECONDS` the job `evaluation.decide` (`sweep`):

1. reads at most `BATCH` open pull requests of the listed, coordinated core repositories after the pass's position, in
   the order of the partial index `core_pull_open_number` (as `agent_hub.prflow.store.candidates` does); a full batch
   moves the position on, a shorter one reached the end and the next pass starts a new cycle. So every open pull
   request is assessed again in every cycle, without exception and without a selection (point 5), and a change of the
   database is assessed within one cycle;
2. assesses each of them as the merge executor does (`agent_hub.mergepolicy.engine.inputs_of`, `assess` and
   `failing`): one statement by the pull request's key reads the reader's row (`hub.core_pull`, `hub.core_repo`) and
   the kept facts of its head (`hub.core_pull_facts`), which are taken only while they are fresh
   (`agent_hub.automerge.hubfacts.fresh`); missing, stale or failed facts are blockers of the decision and never
   trigger a read (point 4). While the switch `records_decide` is on, Review 1 and Review 2 are those of the pull
   request's review columns, which only review records set then (`agent_hub.automerge.review_columns`), never those
   the kept facts carry from the comments; the rest of the facts stays as built. Nothing here reads GitHub. The
   hub-wide gates of the executor's assessor that refuse every request (`gates`: `assessment_unavailable` without
   `merge_executor`, `merge_criteria` without `merge_criteria_hub` or the hub's kept-constraints check) come first
   among the blockers and turn `merge` and `person` into `blocked`.
   While the switch `finding_classes` is on, an open merge blocker of the pull request (`p.open_blockers`, read by the
   same statement) is the blocker `merge_blockers`, as the executor's assessor asks it (ADR-2294).
   What the decision does not cover: the conditions of one merge request - its origin (a person's request, a merge
   order, the hub's own paths), the workgroup's own kept constraints (ADR-1316 D-7, `engine.HubAssessor.criteria`) and
   the grant, freeze and pin checks of the executor. So `merge` means "the pull request's own rules pass and no hub-wide
   gate is closed", never "a request would be merged"; no consumer may treat a stored `merge` as mergeable before
   these are added (ADR-1869 sections 3 and 4);
3. writes the decision by the key into `hub.core_pull_decision` (migration `20261222132748_e93_pull_decision`): the
   head, the head the facts named, the verdict, every failing rule (point 6, not only the first), the policy version
   the executor pins (`engine.VERSION`) and the times it read. A verdict `merge` that does not name exactly the head
   or names a blocker is contradictory: it is stored as `unknown` with `decision_contradictory` first (fail closed);
4. ends, in one statement, at most `ENDED_BATCH` decisions whose pull request is no longer open or whose repository is
   no longer listed or coordinated (`verdict` `ended`, through the partial index `core_pull_decision_live`).

Every statement is a point read or write by a key, or bounded by `LIMIT` on an index, and runs in a transaction of its
own pull request (ADR-1191). The decision is a record: no consumer reads it yet, and the executor still assesses every
request itself right before its write (ADR-1688); the consumers move onto the Agent DB with the work packages of
ADR-2032 (ADR-1869 section 4). Off, the job reads and writes nothing.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.automerge import review_columns
from agent_hub.db.pool import transaction
from agent_hub.features import (
    E93_AGENT_DB_AUTHORITY,
    FINDING_CLASSES,
    MERGE_CRITERIA_HUB,
    MERGE_EXECUTOR,
    RECORDS_DECIDE,
    Switches,
)
from agent_hub.mergepolicy import contract, engine
from agent_hub.mergepolicy.assess import assess
from agent_hub.merging.policy import Pinned

LOG = logging.getLogger("agent_hub.evaluation")

INTERVAL_SECONDS = 60.0
BATCH = 100
"""The most open pull requests one pass assesses (step 1)."""
ENDED_BATCH = 100
"""The most decisions one pass ends (step 4)."""
FIRST = (UUID(int=0), 0)
"""The position before every pull request."""
ORIGIN = "evaluation"
"""The origin the assessment is given: no merge order, no person's request (`engine.inputs_of`)."""
ENDED = "ended"
VERDICTS = frozenset((*contract.VERDICTS, ENDED))
CONTRADICTORY = "decision_contradictory"
FAILED = "assessment_failed"
UNASSESSED = "assessment_unavailable"
"""The reason of the fail-closed assessor `agent_hub.merging.policy.Unassessed`, in place while `merge_executor` is
off (`gates`)."""
MAX_BLOCKERS = 64
"""The most blockers a decision keeps (the table's CHECK)."""
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

_OPEN = (
    "SELECT p.repo_id, p.number FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND (p.repo_id, p.number) > (%s, %s)"
    " ORDER BY p.repo_id, p.number LIMIT %s"
)
"""Step 1: the next open pull requests after the position, on `core_pull_open_number`."""
_ROW = (
    "SELECT r.default_branch, p.head, p.head_sha, f.head_sha, f.facts, f.checks_read, f.failure, f.built_at,"
    " f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure, r.id, p.number,"
    " r.org_id, r.full_name, p.base, p.state, (r.unlisted_at IS NULL AND r.coordinated), p.open_blockers"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s"
)
"""Step 2: the pull request, its repository and the kept facts of its head, by the pull request's key; the first 15
columns are those of `engine._ROW` after its origin, the last one (`p.open_blockers`) is its column after `p.number`,
which the assessment asks only while the switch `finding_classes` is on (ADR-2294). The statement while the switch
`records_decide` is off."""
OPEN_BLOCKERS = 20
"""The index of `p.open_blockers` in `_ROW` and `_ROW_RECORDED`."""
_ROW_RECORDED = (
    "SELECT r.default_branch, p.head, p.head_sha, f.head_sha, f.facts, f.checks_read, f.failure, f.built_at,"
    " f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure, r.id, p.number,"
    " r.org_id, r.full_name, p.base, p.state, (r.unlisted_at IS NULL AND r.coordinated), p.open_blockers, "
    + review_columns.COLUMNS
    + " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s"
)
"""`_ROW` with the review columns of the pull request from position `REVIEWS` on (`review_columns.COLUMNS`), read only
while the switch `records_decide` is on."""
REVIEWS = 21
"""The position of the review columns in `_ROW_RECORDED`."""
_WRITE = (
    "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers,"
    " rule_version, assessed_at, facts_built_at, source_changed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (repo_id, number) DO UPDATE SET org_id = EXCLUDED.org_id, head_sha = EXCLUDED.head_sha,"
    " assessed_sha = EXCLUDED.assessed_sha, verdict = EXCLUDED.verdict, blockers = EXCLUDED.blockers,"
    " rule_version = EXCLUDED.rule_version, assessed_at = EXCLUDED.assessed_at,"
    " facts_built_at = EXCLUDED.facts_built_at, source_changed_at = EXCLUDED.source_changed_at"
)
"""Step 3: the decision, by the pull request's key."""
_END = (
    "UPDATE hub.core_pull_decision SET verdict = 'ended', assessed_sha = NULL, blockers = '{}', assessed_at = %s"
    " WHERE (repo_id, number) IN (SELECT d.repo_id, d.number FROM hub.core_pull_decision d"
    " JOIN hub.core_pull p ON p.repo_id = d.repo_id AND p.number = d.number JOIN hub.core_repo r ON r.id = d.repo_id"
    " WHERE d.verdict <> 'ended' AND (p.state <> 'open' OR r.unlisted_at IS NOT NULL OR NOT r.coordinated)"
    " ORDER BY d.repo_id, d.number LIMIT %s)"
)
"""Step 4: the decisions whose pull request ended, on `core_pull_decision_live`."""

_after: list[tuple[UUID, int]] = [FIRST]
"""The position of the cycle (step 1), in this process's memory: a restart starts a new cycle."""


@dataclass(frozen=True)
class Decision:
    """The decision of one head (module docstring, step 3)."""

    verdict: str
    assessed_sha: str | None
    blockers: tuple[str, ...]


def _blockers(codes: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(code) for code in codes))[:MAX_BLOCKERS]


def gates(switches: Switches) -> tuple[str, ...]:
    """The hub-wide gates of the executor's assessor that refuse every request whatever the pull request (step 2), as
    the hub's start installs it (`agent_hub.mergepolicy.engine.install`): without the switch `merge_executor` the
    assessor stays `policy.Unassessed` (`assessment_unavailable`); without the owner's switch `merge_criteria_hub` or
    without the hub's check of the kept constraints (`engine.keeps_criteria`) every request fails on `merge_criteria`
    (ADR-1316 D-7, `engine.HubAssessor.assess`)."""
    found: list[str] = []
    if not switches.enabled(MERGE_EXECUTOR):
        found.append(UNASSESSED)
    if not switches.enabled(MERGE_CRITERIA_HUB) or not engine.keeps_criteria():
        found.append(engine.CRITERIA)
    return tuple(found)


def decision_of(
    row: Sequence[Any],
    repo: str,
    base: str,
    now: datetime,
    hub_gates: Sequence[str] = (),
    *,
    classes: bool = False,
    records: bool = False,
) -> Decision:
    """The decision on `row` (`_ROW`: the columns of `engine._ROW` after its origin, then the pull request's own; with
    `records` also the review columns from `REVIEWS` on, as `_ROW_RECORDED` reads them) for the pull request's current
    head, fail closed: a failed assessment is `unknown` with `assessment_failed`, a contradictory `merge` is `unknown`,
    and the closed `hub_gates` (`gates`) come first among the blockers and turn `merge` and `person` into `blocked`.
    With `classes` (the switch `finding_classes`, ADR-2294) an open merge blocker of the pull request (`OPEN_BLOCKERS`)
    is the blocker `merge_blockers`, as the executor's assessor asks it. With `records` (the switch `records_decide`)
    Review 1 and Review 2 are those of the review columns, which only review records set then, never those the kept
    facts carry from the comments (`engine.inputs_of`)."""
    head_sha = str(row[2])
    request = Pinned("", repo, int(row[14]), base, head_sha, engine.VERSION, 0, origin=ORIGIN, person=False)
    blockers_read = row[OPEN_BLOCKERS] if len(row) > OPEN_BLOCKERS else None
    reviews = tuple(row[REVIEWS : REVIEWS + review_columns.COUNT]) if records else ()
    try:
        # the executor's row: its origin, the 15 columns, `open_blockers` (`engine.OPEN_BLOCKERS`), the review columns
        inputs, _origin = engine.inputs_of(
            (ORIGIN, *row[:15], blockers_read, *reviews), request, now, classes=classes, records=records
        )
        found = assess(inputs)
    except Exception as error:  # an assessment that fails is no decision: it blocks (point 4)
        # one line, no traceback: the same kept facts fail again in every cycle until the reader builds them anew
        LOG.warning("evaluation.decide assessment repo=%s number=%s failed: %s", repo, row[14], type(error).__name__)
        return Decision("unknown", None, _blockers((*hub_gates, FAILED)))
    assessed = found.head_sha if isinstance(found.head_sha, str) and _SHA.fullmatch(found.head_sha) else None
    blockers: tuple[str, ...] = tuple(engine.failing(found))
    verdict = found.verdict if found.verdict in contract.VERDICTS else "unknown"
    if verdict == "merge" and (assessed != head_sha or blockers):
        verdict, blockers = "unknown", (CONTRADICTORY, *blockers)
    if hub_gates:
        # the executor refuses every request on these before the pull request's own rules (`engine.HubAssessor`)
        blockers = (*hub_gates, *blockers)
        verdict = "blocked" if verdict in ("merge", "person") else verdict
    return Decision(verdict, assessed, _blockers(blockers))


def decide_one(
    connection: Any,
    repo_id: UUID,
    number: int,
    now: datetime,
    hub_gates: Sequence[str] = (),
    *,
    classes: bool = False,
    records: bool = False,
) -> str:
    """Assess one pull request and store its decision (steps 2 and 3); its verdict, or `not_open` for a pull request
    that is gone, closed or whose repository is no longer listed or coordinated (step 4 ends its decision). `classes`:
    the switch `finding_classes`, `records`: the switch `records_decide` (`decision_of`); the pull request is one of a
    listed coordinated repository here."""
    row = connection.execute(_ROW_RECORDED if records else _ROW, (repo_id, number)).fetchone()
    if row is None or row[18] != "open" or not row[19]:
        return "not_open"
    decision = decision_of(row, str(row[16]), str(row[17]), now, hub_gates, classes=classes, records=records)
    connection.execute(
        _WRITE,
        (
            repo_id,
            number,
            row[15],
            row[2],
            decision.assessed_sha,
            decision.verdict,
            list(decision.blockers),
            engine.VERSION,
            now,
            row[7],
            row[9],
        ),
    )
    return decision.verdict


def decide_switched(connection: Any, repo_id: UUID, number: int, now: datetime, switches: Switches) -> str:
    """`decide_one` with everything the hub's `switches` decide about it - the hub-wide gates (`gates`) and the rule
    `merge_blockers` of the switch `finding_classes` (ADR-2294) and the review columns of the switch `records_decide` -
    for a caller that decides one pull request outside the job's pass, such as the transaction that stores a review
    record, so its decision is the one the next pass stores."""
    return decide_one(
        connection,
        repo_id,
        number,
        now,
        gates(switches),
        classes=switches.enabled(FINDING_CLASSES),
        records=switches.enabled(RECORDS_DECIDE),
    )


def sweep(context: Any) -> dict[str, int]:
    """One pass of the job `evaluation.decide` (module docstring); the count of each outcome, empty while off."""
    if not context.config.features.enabled(E93_AGENT_DB_AUTHORITY):
        return {}
    now = context.clock()
    hub_gates = gates(context.config.features)
    classes = context.config.features.enabled(FINDING_CLASSES)
    records = context.config.features.enabled(RECORDS_DECIDE)
    with transaction(context.pool) as connection:
        rows = connection.execute(_OPEN, (*_after[0], BATCH)).fetchall()
    found = [(cast(UUID, row[0]), int(row[1])) for row in rows]
    _after[0] = found[-1] if len(found) == BATCH else FIRST
    counted: dict[str, int] = {}
    for repo_id, number in found:
        try:
            with transaction(context.pool) as connection:
                outcome = decide_one(connection, repo_id, number, now, hub_gates, classes=classes, records=records)
        except Exception:  # one pull request's failure never stops the pass
            LOG.exception("evaluation.decide repo=%s number=%d failed", repo_id, number)
            outcome = "failed"
        counted[outcome] = counted.get(outcome, 0) + 1
    with transaction(context.pool) as connection:
        ended = connection.execute(_END, (now, ENDED_BATCH)).rowcount
    if ended:
        counted[ENDED] = counted.get(ENDED, 0) + ended
    return counted
