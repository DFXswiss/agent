"""The projector: the stored GitHub deliveries into the mirror, one at a time (ADR-2032 S3a, plan section 4.2).

The job `ghmirror.project` (`agent_hub.ghmirror.jobs`) reads `hub.github_delivery_raw` in the order of `seq` after its
own position (`hub.gh_position`, the row `projector`), outside GitHub's request and after the webhook route's commit,
like the relay of ADR-1937 section 4.5; the webhook route keeps its statements. One delivery is one transaction:

1. the try lock `LOCK` keeps a second hub process out without waiting (the relay's `store.RELAY_LOCK` pattern);
2. `NEXT` reads the next stored delivery by the primary key of `hub.github_delivery_raw`;
3. its facts (`agent_hub.ghmirror.facts.read`) are written in a savepoint (`agent_hub.ghmirror.store.apply`);
4. `COUNT` counts the delivery per UTC day by its outcome and name in `hub.gh_count`, and `ADVANCE` moves the
   position.

A delivery the projector cannot apply does not stop it: the savepoint is rolled back alone, the failure is recorded in
`hub.gh_sync_reason` - `unreadable` for a body that is no JSON object, `field_missing` with the field for a known event
whose payload lacks one, `failed` with the class of the error for a value of its content the reader or a check of the
database refuses (`CONTENT_ERRORS`) -, counted, and the position moves on. The reason names the repository and the
object of the payload as far as it can be read (`facts.named`): an object's reason stays open until a newer fact of
it closes it, and a reason of kind `delivery` - no object readable - is a recorded event, closed as it is recorded
(`store.record_reason`); a body that is no JSON object names nothing, and its repository is the stored delivery's
(`hub.github_delivery_raw.repository` of its `seq`). An error of the
database itself - inside the savepoint or outside it - rolls the whole step back, so the position stays and the next
pass takes the delivery again. An event or action this version does not
project is counted `skipped` by its name; its repository is still kept.

A pass projects at most `PASS_LIMIT` deliveries; the job runs every `PASS_SECONDS` while the switch `github_mirror`
is on (`src/agent_hub/features.json`), and reads and writes nothing while it is off.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.features import GITHUB_MIRROR
from agent_hub.ghmirror import facts, store

LOG = logging.getLogger("agent_hub.ghmirror")
PASS_SECONDS = 1.0
PASS_LIMIT = 500
"""Deliveries one pass projects at most; the measured peak was 6 417 deliveries an hour (plan section 9)."""
LOCK = "SELECT pg_try_advisory_xact_lock(hashtext('hub.gh_position'))"
NEXT = (
    "SELECT r.seq, r.event, r.body, r.received_at, CASE WHEN h.kind = 'owner' THEN h.owner END"
    " FROM hub.github_delivery_raw r"
    " LEFT JOIN hub.github_hook h ON h.id = r.hook_id"
    " WHERE r.seq > (SELECT seq FROM hub.gh_position WHERE name = 'projector') ORDER BY r.seq LIMIT 1"
)
ADVANCE = "UPDATE hub.gh_position SET seq = %s, moved_at = %s WHERE name = 'projector' AND seq < %s"
COUNT = (
    "INSERT INTO hub.gh_count (day, outcome, name, count) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (day, outcome, name) DO UPDATE SET count = hub.gh_count.count + EXCLUDED.count"
)
STATEMENTS = (LOCK, NEXT, ADVANCE, COUNT)
"""The projector's own statements beside those of `store.STATEMENTS`."""
CONTENT_ERRORS: tuple[type[BaseException], ...] = (
    ValueError,
    TypeError,
    RecursionError,
    psycopg.DataError,
    psycopg.IntegrityError,
)
"""The errors of a delivery's own content (module docstring): a value the reader or a check of the database refuses.
Every other error - a cancelled statement, a lock or statement timeout, a deadlock, a serialization failure, a full
disk, a lost connection (`psycopg.OperationalError`, `InterfaceError` and the rest) - is the database's: it propagates,
the step rolls back and the position stays."""


@dataclass(frozen=True)
class Step:
    """One projected delivery: its `seq`, the outcome it was counted by and the name (`hub.gh_count`)."""

    seq: int
    outcome: str
    name: str


def payload_of(body: bytes) -> dict[str, Any] | None:
    """The JSON object of a stored body, None for a body that is none (`unreadable`)."""
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def count(connection: Any, outcome: str, name: str, now: datetime, by: int = 1) -> None:
    """Add `by` to the count of `outcome` and `name` on the UTC day of `now`."""
    connection.execute(COUNT, (now.date(), outcome, name, by))


def _project(connection: Any, delivery: store.Delivery, event: str, body: bytes, now: datetime) -> tuple[str, str]:
    """Apply one delivery in a savepoint (module docstring); the outcome and name it is counted by."""
    seq = delivery.seq
    payload = payload_of(body)
    if payload is None:
        store.record_reason(connection, store.Subject("delivery"), "unreadable", seq, now)
        return "unreadable", event
    try:
        with connection.transaction():
            found = facts.read(event, payload)
            applied = store.apply(connection, found, delivery, now)
    except facts.Missing as missing:
        repository_id = facts.named(event, payload)[2]
        subject = store.Subject(missing.kind, missing.object_id, repository_id)
        store.note_reason(connection, subject, "field_missing", seq, now, detail=missing.field)
        return "failed", event
    except CONTENT_ERRORS as exc:  # the savepoint is rolled back alone; the position moves on (module docstring)
        LOG.warning("ghmirror.project seq=%d event=%s failed (%s)", seq, event, type(exc).__name__)
        subject = store.Subject(*facts.named(event, payload))
        store.note_reason(connection, subject, "failed", seq, now, detail=type(exc).__name__)
        return "failed", event
    for table in applied.ties:
        count(connection, "tie", table, now)
    if found.skipped is not None:
        return "skipped", found.skipped
    return "projected", event


def project_one(connection: Any, now: datetime) -> Step | None:
    """Project the next stored delivery in the caller's transaction; None when none waits or another projector runs."""
    if not connection.execute(LOCK).fetchone()[0]:
        return None
    row = connection.execute(NEXT).fetchone()
    if row is None:
        return None
    seq, event, body = int(row[0]), str(row[1]), bytes(row[2])
    delivery = store.Delivery(seq, row[3], None if row[4] is None else str(row[4]))
    outcome, name = _project(connection, delivery, event, body, now)
    count(connection, outcome, name, now)
    connection.execute(ADVANCE, (seq, now, seq))
    return Step(seq, outcome, name)


def drain(context: Any, limit: int = PASS_LIMIT, clock: Callable[[], datetime] | None = None) -> int:
    """One pass (module docstring): the deliveries it projected."""
    now_of = clock or context.clock
    projected = 0
    while projected < limit:
        with transaction(context.pool) as connection:
            step = project_one(connection, now_of())
        if step is None:
            break
        projected += 1
    return projected


def run_job(context: Any) -> None:
    """The job `ghmirror.project`: one pass while the switch `github_mirror` is on."""
    if context.config.features.enabled(GITHUB_MIRROR):
        drain(context)
