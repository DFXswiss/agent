"""The projector: the stored GitHub deliveries into the mirror, one at a time (ADR-2032 S3a, plan section 4.2).

The job `ghmirror.project` (`agent_hub.ghmirror.jobs`) reads `hub.github_delivery_raw` in the order of `seq` after its
own position (`hub.gh_position`, the row `projector`), outside GitHub's request and after the webhook route's commit,
like the relay of ADR-1937 section 4.5; the webhook route keeps its statements. One delivery is one transaction:

1. the try lock `LOCK` keeps a second hub process out without waiting (the relay's `store.RELAY_LOCK` pattern);
2. `STATE` reads the position and the state of a rebuild: a requested rebuild starts, a clearing takes its next batch
   instead of a delivery (`agent_hub.ghmirror.rebuild`, each step a transaction of its own);
3. `NEXT` reads the next stored delivery by the primary key of `hub.github_delivery_raw`, with the GitHub owner the
   webhook route stored with it after checking it against the hook (ADR-2032 S3b): every row it writes is bound to
   that owner (`agent_hub.ghmirror.store`, "The binding");
4. its facts (`agent_hub.ghmirror.facts.read`) are written in a savepoint (`agent_hub.ghmirror.store.apply`) - during
   a rebuild's replay up to `replay_until` the rows and the event, without new reasons;
5. `COUNT` counts the delivery per UTC day by its outcome and name in `hub.gh_count` and in its running total of
   `hub.gh_total` in one statement (`agent_hub.ghmirror.totals`; not during a replay: each delivery is counted once),
   and `ADVANCE` moves the position and ends a replay that reached its end.

A delivery the projector cannot apply does not stop it: the savepoint is rolled back alone, the failure is recorded in
`hub.gh_sync_reason` - `unreadable` for a body that is no JSON object, `field_missing` with the field for a known event
whose payload lacks one, `failed` with the class of the error for every other error inside the savepoint that is not
one of `DATABASE_ERRORS` -, counted, and the position moves on. The reason names the repository
and the object of the payload as far as it can be read (`facts.named`): an object's reason stays open until a newer
fact of it closes it, and a reason of kind `delivery` - no object readable - is a recorded event, closed as it is
recorded (`store.record_reason`); a body that is no JSON object names nothing, and its repository is the stored
delivery's (`hub.github_delivery_raw.repository` of its `seq`). An error that is no delivery's fault
(`DATABASE_ERRORS`) - inside the savepoint or outside it - rolls the whole step back, so the position stays and the
next pass takes the delivery again. An event or action this version does not project is counted `skipped` by its name;
its repository is still kept. A readable delivery whose stored owner is unknown speaks for no owner: it writes nothing,
is counted `failed` and gets the reason `owner` of kind `delivery`, recorded closed (the webhook route stores no such
delivery since it checks the owner, so this guards a row of another writer); a replay with the switch
`github_mirror_checks_model` on records it once more where it names a commit no record of it names yet, which keeps
that commit `unknown` for every owner.

A pass projects at most `PASS_LIMIT` deliveries; the job runs every `PASS_SECONDS` while the switch `github_mirror`
is on (`src/agent_hub/features.json`), and reads and writes nothing while it is off.

The judge of the red branches (ADR-4679) reads the workflow runs and merges of the mirror, so `drain` tells it at the
end of a pass of every run that ended and every merge in it, in one statement (`_told`,
`agent_hub.pulls.redbranch.told.ended`); a replay tells nothing new.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import psycopg

from agent_hub.automerge import asked
from agent_hub.db.pool import transaction
from agent_hub.features import FINDING_CLASSES, GITHUB_MIRROR, GITHUB_MIRROR_CHECKS_MODEL
from agent_hub.ghmirror import checks, facts, rebuild, reviews, store, totals
from agent_hub.pulls.redbranch import told

LOG = logging.getLogger("agent_hub.ghmirror")
PASS_SECONDS = 1.0
PASS_LIMIT = 500
"""Deliveries one pass projects at most; the measured peak was 6 417 deliveries an hour (plan section 9)."""
LOCK = "SELECT pg_try_advisory_xact_lock(hashtext('hub.gh_position'))"
STATE = (
    "SELECT seq, replay_until, clearing, rebuild_requested_at IS NOT NULL, clear_table, cleared_through,"
    " cleared_attempt, cleared_owner FROM hub.gh_position WHERE name = 'projector'"
)
NEXT = "SELECT seq, event, body, received_at, owner FROM hub.github_delivery_raw WHERE seq > %s ORDER BY seq LIMIT 1"
ADVANCE = (
    "UPDATE hub.gh_position SET seq = %s, moved_at = %s,"
    " replay_until = CASE WHEN replay_until <= %s THEN NULL ELSE replay_until END"
    " WHERE name = 'projector' AND seq < %s"
)
ADVANCE_CHECKS = (
    "UPDATE hub.gh_position SET seq = %(seq)s, moved_at = %(now)s,"
    " replay_until = CASE WHEN replay_until <= %(seq)s THEN NULL ELSE replay_until END,"
    " checks_since = CASE WHEN seq = 0 AND checks_cleared THEN 0 WHEN checks_through = seq THEN checks_since"
    " ELSE %(seq)s END, checks_through = %(seq)s WHERE name = 'projector' AND seq < %(seq)s"
)
"""`ADVANCE` of a step with the switch `github_mirror_checks_model` on (ADR-2032 S4): it also keeps from which `seq`
S4's events were projected without a gap (`checks_since`, read by `agent_hub.ghmirror.ci`): 0 when the step follows
the position 0 and S4's tables were empty there (`checks_cleared`: a replay after a clearing that emptied them, or a
projector that never ran), unchanged when the step before it also ran with the switch on (`checks_through`), else this
step's `seq`, since the deliveries before it were taken with the switch off or S4's tables still hold rows of an
earlier pass. With the switch off `ADVANCE` runs as before and moves neither column."""
RECORDED = (
    "SELECT 1 FROM hub.gh_sync_reason s WHERE s.repository_id = %s AND s.head_sha = %s AND s.head_sha IS NOT NULL"
    " AND (s.closed_at IS NULL OR s.kind = 'delivery') AND s.seq = %s LIMIT 1"
)
"""Whether a reason of a delivery's `seq` names its commit already (`_failed`), by the partial index
`gh_sync_reason_head` (`repository_id`, `head_sha`, `seq`; its predicate written as the index writes it): one entry
of the delivery or none, however many records name the commit (hub migration
`20261224090005_github_mirror_reason_head_seq`)."""
COUNT = (
    "WITH day AS (INSERT INTO hub.gh_count (day, outcome, name, count) VALUES (%(day)s, %(outcome)s, %(name)s, %(by)s)"
    " ON CONFLICT (day, outcome, name) DO UPDATE SET count = hub.gh_count.count + EXCLUDED.count)"
    " INSERT INTO hub.gh_total (figure, label, name, count) SELECT 'count', %(outcome)s, CASE WHEN EXISTS (SELECT 1"
    " FROM hub.gh_total t WHERE t.figure = 'count' AND t.label = %(outcome)s AND t.name = %(name)s) OR (SELECT"
    " count(*) FROM (SELECT 1 FROM hub.gh_total t WHERE t.figure = 'count' AND t.label = %(outcome)s LIMIT %(names)s)"
    " n) < %(names)s THEN %(name)s ELSE %(other)s END, %(by)s"
    " ON CONFLICT (figure, label, name) DO UPDATE SET count = hub.gh_total.count + EXCLUDED.count"
)
"""The count of a delivery or a tie on its UTC day in `hub.gh_count` and in its running total (`agent_hub.ghmirror.
totals`) in one statement: a name the outcome's total does not hold yet is added as its own while the outcome holds
fewer than `totals.NAMES_MAX` names, else to `totals.OTHER`; both reads go by the primary key of `hub.gh_total`."""
STATEMENTS = (LOCK, STATE, NEXT, ADVANCE, COUNT)
"""The projector's own statements beside those of `store.STATEMENTS`; `ADVANCE_CHECKS` and `RECORDED` of S4 are timed by
`tests/platform/hub/ghmirror/test_checks_timing.py`."""
DATABASE_ERRORS: tuple[type[Exception], ...] = (
    psycopg.OperationalError,
    psycopg.InterfaceError,
    psycopg.InternalError,
    psycopg.errors.UndefinedTable,
    psycopg.errors.UndefinedColumn,
    psycopg.errors.InsufficientPrivilege,
    MemoryError,
)
"""The errors that are no delivery's fault (module docstring): of the database itself - a cancelled statement, a lock
or statement timeout, a deadlock, a serialization failure, a full disk (`psycopg.OperationalError` and its subclasses),
a lost connection (`psycopg.InterfaceError`), an internal error (`psycopg.InternalError`) -, of its schema or grants - a
half-applied migration or a missing privilege (`UndefinedTable`, `UndefinedColumn`, `InsufficientPrivilege`) - and of
the hub process (`MemoryError`). They propagate, the step rolls back and the position stays. Every other error inside
the savepoint is the delivery's own (a `DataError`, an `IntegrityError`, any other exception): whatever is
deterministic in a delivery fails it alone and never stalls the projector for every owner."""


@dataclass(frozen=True)
class Step:
    """One step: a projected delivery with its `seq`, the outcome it was counted by and the name (`hub.gh_count`); a
    delivery of a rebuild's replay has the outcome `replayed` (not counted); a step of the rebuild's start or clearing
    has `seq` 0, the outcome `rebuild` and the name `start`, the table it cleared or `cleared`. `pulls` are the pull
    requests it wrote a first row of or a merge with its commit (`store.Applied.pulls`)."""

    seq: int
    outcome: str
    name: str
    pulls: tuple[tuple[int, int], ...] = field(default=(), compare=False)


def payload_of(body: bytes) -> dict[str, Any] | None:
    """The JSON object of a stored body, None for a body that is none (`unreadable`)."""
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def count(connection: Any, outcome: str, name: str, now: datetime, by: int = 1) -> None:
    """Add `by` to the count of `outcome` and `name` on the UTC day of `now` and to its running total (`COUNT`)."""
    connection.execute(COUNT, count_params(outcome, name, now, by))


def count_params(outcome: str, name: str, now: datetime, by: int = 1) -> dict[str, Any]:
    """The parameters of `COUNT`."""
    return {
        "day": now.date(),
        "outcome": outcome,
        "name": name,
        "by": by,
        "names": totals.NAMES_MAX,
        "other": totals.OTHER,
    }


def _failed(
    connection: Any,
    subject: store.Subject,
    cause: str,
    seq: int,
    *,
    now: datetime,
    detail: str | None,
    record: bool,
) -> None:
    """The reason of the delivery `seq` that failed (`store.note_reason`): also in a replay for an object; for a
    delivery whose object cannot be read or that names no owner (kind `delivery`) in a replay only where it names a
    commit (S4, `subject.head_sha`) and no record of its `seq` names that commit yet (`RECORDED`), so a delivery stored
    with the switch off and replayed with it on keeps its commit `unknown` - for its owner, and for every owner where it
    names none (`agent_hub.ghmirror.ci.UNHELD`) - and a second replay records nothing twice."""
    if record or subject.kind != "delivery":
        store.note_reason(connection, subject, cause, seq, now, detail=detail)
    elif subject.head_sha is not None and subject.repository_id is not None:
        found = connection.execute(RECORDED, (subject.repository_id, subject.head_sha, seq)).fetchone()
        if found is None:
            store.note_reason(connection, subject, cause, seq, now, detail=detail)


@dataclass(frozen=True)
class Stored:
    """One stored delivery as `NEXT` reads it: its `seq`, event, body, arrival and the owner the webhook route stored
    with it (None when it names none)."""

    seq: int
    event: str
    body: bytes
    received_at: datetime
    owner: str | None


def _told(found: facts.Facts, owner: str) -> list[told.Commit]:
    """The commit of a workflow run that ended or of a merge, for the judge of the red branches (module docstring)."""
    pull, run = found.pull, None if found.checks is None else found.checks.fact
    if pull is not None and pull.merged and pull.merge_sha is not None:
        return [told.Commit(pull.repository_id, owner, pull.merge_sha)]
    if isinstance(run, checks.WorkflowRunFact) and run.status == "completed":
        return [told.Commit(run.repository_id, owner, run.head_sha)]
    return []


def _project(
    connection: Any,
    stored: Stored,
    now: datetime,
    pulls: list[tuple[int, int]],
    *,
    record: bool,
    checks_on: bool = False,
    classes: bool = False,
    ended: list[told.Commit] | None = None,
) -> tuple[str, str]:
    """Apply one delivery in a savepoint (module docstring); the outcome and name it is counted by; `pulls` takes the
    pull requests of `Step.pulls`. Without `record` (a rebuild's replay) it writes the rows and the event and counts
    nothing (`agent_hub.ghmirror.rebuild`); a delivery that fails again keeps or opens its object's reason
    (`store.note_reason`), and one of kind `delivery` - no object readable or no owner named, recorded closed at its
    first projection - is recorded again only with a commit no record of it names yet (`_failed`). Every row and reason
    is bound to the delivery's owner; a readable delivery without one writes nothing (module docstring). `ended` takes
    the commits of `_told`."""
    seq, event, owner = stored.seq, stored.event, stored.owner
    payload = payload_of(stored.body)
    if payload is None:
        if record:
            store.record_reason(connection, store.Subject("delivery", owner=owner), "unreadable", seq, now)
        return "unreadable", event
    if owner is None:  # recorded at its first projection, and in a replay with the commit it names (`_failed`)
        head = checks.head_of(event, payload) if checks_on else None  # S4: the commit it names stays unknown
        subject = store.Subject("delivery", None, checks.named(event, payload)[2], None, head)
        _failed(connection, subject, "owner", seq, now=now, detail=None, record=record)
        return "failed", event
    delivery = store.Delivery(seq, stored.received_at, owner)
    try:
        with connection.transaction():
            found = checks.read_all(event, payload, enabled=checks_on, **({"classes": True} if classes else {}))
            applied = store.apply(connection, found, delivery, now, record=record)
    except facts.Missing as missing:
        head = checks.head_of(event, payload) if checks_on else None  # S4: the commit the failed delivery names
        repository = checks.named(event, payload)[2]
        subject = store.Subject(missing.kind, missing.object_id, repository, owner, head)
        _failed(connection, subject, "field_missing", seq, now=now, detail=missing.field, record=record)
        return "failed", event
    except DATABASE_ERRORS:
        raise
    except Exception as exc:  # the delivery's own: the savepoint is rolled back alone, the position moves on
        LOG.warning("ghmirror.project seq=%d event=%s failed (%s)", seq, event, type(exc).__name__)
        if checks_on or event in reviews.EVENTS:  # S4's events and the reviews' name their own objects, S4's a commit
            subject = store.Subject(*checks.named(event, payload), owner, checks.head_of(event, payload))
        else:
            subject = store.Subject(*facts.named(event, payload), owner)
        _failed(connection, subject, "failed", seq, now=now, detail=type(exc).__name__, record=record)
        return "failed", event
    pulls.extend(applied.pulls)
    for table in applied.ties:
        count(connection, "tie", table, now)
    if found.skipped is not None:
        return "skipped", found.skipped
    if record and ended is not None:
        ended.extend(_told(found, owner))
    return "projected", event


def project_one(
    connection: Any,
    now: datetime,
    *,
    checks_on: bool = False,
    classes: bool = False,
    ended: list[told.Commit] | None = None,
) -> Step | None:
    """Take the next step in the caller's transaction: a rebuild's start or a batch of its clearing
    (`agent_hub.ghmirror.rebuild`), else the next stored delivery; None when none waits or another projector runs.
    `checks_on` (the switch `github_mirror_checks_model`) projects the events of S4 as well
    (`agent_hub.ghmirror.checks`); off, they are skipped as S3a skips them. `classes` (the switch `finding_classes`,
    ADR-2294) reads a comment's review as the hub's reader of pull requests reads it (`facts._review`). `ended` takes
    the commits the caller tells the judge of the red branches after its commit (`_told`)."""
    if not connection.execute(LOCK).fetchone()[0]:
        return None
    position, replay_until, clearing, requested, table, *after = connection.execute(STATE).fetchone()  # seeded
    if requested and not clearing:
        connection.execute(rebuild.START, (now,))
        return Step(0, "rebuild", "start")
    if clearing:
        key = (int(after[0]), int(after[1]), str(after[2]))
        return Step(0, "rebuild", rebuild.clear_step(connection, now, table, key, checks_on=checks_on))
    row = connection.execute(NEXT, (position,)).fetchone()
    if row is None:
        return None
    stored = Stored(int(row[0]), str(row[1]), bytes(row[2]), row[3], None if row[4] is None else str(row[4]))
    seq = stored.seq
    replaying = replay_until is not None and seq <= replay_until
    named = {"classes": True} if classes else {}
    pulls: list[tuple[int, int]] = []
    outcome, name = _project(
        connection, stored, now, pulls, record=not replaying, checks_on=checks_on, ended=ended, **named
    )
    if not replaying:
        count(connection, outcome, name, now)
    if checks_on:
        connection.execute(ADVANCE_CHECKS, {"seq": seq, "now": now})
    else:
        connection.execute(ADVANCE, (seq, now, seq, seq))
    return Step(seq, "replayed" if replaying else outcome, name, tuple(pulls))


def drain(context: Any, limit: int = PASS_LIMIT, clock: Callable[[], datetime] | None = None) -> int:
    """One pass (module docstring): the deliveries it projected. Whose a pull request without a task is rests on the
    author the mirror names, so what its page shows is stored anew after the commit of its first row, and that of every
    open one after a rebuild cleared tables (`agent_hub.automerge.asked`). The commit of a merge is told the same way:
    a merge request may wait for it."""
    now_of = clock or context.clock
    checks_on = context.config.features.enabled(GITHUB_MIRROR_CHECKS_MODEL)
    # ADR-2294: the comments' reviews read as the hub's reader of pull requests reads them (`facts._review`)
    named = {"classes": True} if context.config.features.enabled(FINDING_CLASSES) else {}
    projected = 0
    rebuilt = False
    ended: list[told.Commit] = []
    try:
        while projected < limit:
            with transaction(context.pool) as connection:
                step = project_one(connection, now_of(), checks_on=checks_on, ended=ended, **named)
            if step is None:
                break
            projected += 1
            rebuilt = rebuilt or step.outcome == "rebuild"
            asked.mirrored(step.pulls)
    finally:  # also what a pass that failed later has committed
        told.ended(context.pool, ended)
    if rebuilt:
        asked.every()
    return projected


def run_job(context: Any) -> None:
    """The job `ghmirror.project`: one pass while the switch `github_mirror` is on."""
    if context.config.features.enabled(GITHUB_MIRROR):
        drain(context)
