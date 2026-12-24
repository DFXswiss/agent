"""The hub marks a pull request outside the core repositories ready (docs/platform/pull-request-records.md, "The hub
acts outside the core repositories"): the job `records.outside_write`, behind the switch `pull_records_outside_hub`
(`outside_read.acting`); off, it reads and writes nothing.

Check H3e marks a Ready it accepted on the row of `hub.pull_record_pull` (`outside_ready.MARK`). Every
`INTERVAL_SECONDS` one pass reads at most `LIMIT` such rows that wait for their outcome, the oldest first (`PENDING`,
partial index `pull_record_pull_ready_due`), and carries each out at most once, as `prflow.ready` carries out the
hub's Ready of the core repositories:

1. In a first transaction the row is held by its primary key without waiting (`outside_ready.HELD`, `SKIP LOCKED`: a
   row another process holds is left to it) and revalidated: still the Ready the pass read (its operation) without an
   outcome. A Ready older than `store.LIVE_WINDOW` is `expired`; one of a repository the organization lists now, or one
   the installation no longer reaches (`outside_ready.reached`, the process's scope from memory), is `stale`, and so
   is one whose fresh read names the pull request out of draft already (#2549: someone else marked it ready, so the
   hub's Ready has nothing left to do and never waits for it). While the organization's writer is not available
   (`live.WRITER`, registered by the hub's start, `prflow.ready_writer`) it waits. The hub's newest read and the records
   are asked again (`outside_ready.reason`, for the account the session acted as): a read that is not fresh or does
   not read waits for the reader's next one, any other refusal is `stale`. Then it is claimed (`claimed`) with the node
   ID of that read.
2. Outside every transaction the organization's writer marks it ready (`live.Write` of kind `ready`), so no call holds a
   row or a lock a request waits for (ADR-1191 section 3). GitHub's answer names the head it marked: when that is
   another head than the decided one, a push came between the read and the write, and the writer puts the pull request
   back to draft at once (`draft_hold`, ADR-1298: no unreviewed head leaves draft) - `reverted`, or
   `refused:revert_<code>` and `revert_failed` when that way back fails. An answer without the head is `UNCONFIRMED`
   (#2549): the write may have marked a newer head ready, so the next read is compared once (step 4).
3. A second transaction records the outcome: `done`, `reverted`, `unconfirmed`, `refused:<code>` or `failed`.
4. The comparison, as `prflow.ready` compares an answer without its head with the reader's head: the first read that
   started after the outcome `UNCONFIRMED` turns it into `COMPARE` (`outside_read.WRITE`). A pass takes at most `LIMIT`
   such rows (`COMPARED`, partial index `pull_record_pull_compare`), holds each as in step 1 and decides it from that
   read (`_compared`): the decided head out of draft is `done`, a draft is `unwritten`; a newer head out of draft that
   the hub's own App took out of draft last (`ready_hold.ready.by` `hub`) is put back to draft as in step 2
   (`reverting`, then `reverted`, `refused:revert_<code>` or `revert_failed`), and one a person or another app took out
   of draft is `stale` - the hub never undoes someone else's Ready. While the writer is not available it waits.

A claimed row is never run again, whether or not its outcome was recorded; a session that asks again gets a new mark.
Statements: `PENDING`, `COMPARED`, `outside_ready.HELD`, `outside.LISTED` and `OUTCOME` (the row by its primary key).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any, LiteralString

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.prflow import live, store
from agent_hub.records import outside, outside_read, outside_ready

LOG = logging.getLogger("agent_hub.records")
INTERVAL_SECONDS = 10.0
LIMIT = 20
"""The most waiting Readies one pass reads (`PENDING`), and the most comparisons (`COMPARED`)."""
CLAIMED, DEFERRED, STALE, EXPIRED = "claimed", "deferred", "stale", "expired"
UNCONFIRMED, COMPARE = outside_read.UNCONFIRMED, outside_read.COMPARE
REVERTING, UNWRITTEN = "reverting", "unwritten"
PENDING: LiteralString = (
    "SELECT id, ready_operation FROM hub.pull_record_pull WHERE ready_head IS NOT NULL AND ready_outcome IS NULL"
    " ORDER BY ready_at, id LIMIT %s"
)
"""The Readies that wait for their outcome, the oldest first (one range of `pull_record_pull_ready_due`)."""
COMPARED: LiteralString = (
    "SELECT id, ready_operation FROM hub.pull_record_pull WHERE ready_outcome = 'compare'"
    " ORDER BY ready_at, id LIMIT %s"
)
"""The Readies GitHub answered without their head whose later read waits for the comparison (step 4, one range of
`pull_record_pull_compare`)."""
OUTCOME: LiteralString = (
    "UPDATE hub.pull_record_pull SET ready_outcome = %s, updated_at = %s WHERE id = %s AND ready_operation = %s"
)
"""The outcome of exactly the Ready the pass read, on the row by its primary key."""


def _ours(connection: Any, row: outside_ready.Kept) -> bool:
    """The row is still one the hub acts for: its installation reaches it (`outside_ready.reached`, from memory) and the
    organization does not list it (`outside.LISTED`)."""
    if not outside_ready.reached(github_access.process_scope(), row.org_id, row.repo):
        return False
    return outside.listed(connection, row.org_id, row.repo) is None


def _decided(connection: Any, row: outside_ready.Kept, now: datetime, writer: live.OrgWriters) -> str:
    """Step 1 of the module docstring for a held row: `EXPIRED`, `STALE`, `DEFERRED` or `CLAIMED`."""
    if row.ready_at is None or row.ready_at <= now - store.LIVE_WINDOW:
        return EXPIRED
    if not _ours(connection, row):
        return STALE  # out of the installation's reach, or listed since: the core repositories' path decides it
    facts = outside_ready.fresh(row, now)
    if facts is not None and facts.get("draft") is False:
        return STALE  # out of draft already (#2549): nothing left to do, and nothing to wait for
    if writer.writer_of(row.org_id) is None:
        return DEFERRED
    head, task = str(row.ready_head), row.task_id
    found = outside_ready.reason(row, head_sha=head, task=task, own=row.ready_actor, now=now)
    if found == outside_ready.FACTS_UNAVAILABLE:
        return DEFERRED
    return CLAIMED if found is None else STALE


def _claim(
    connection: Any, pending: Any, now: datetime, writer: live.OrgWriters
) -> tuple[str | None, live.Write | None]:
    """Step 1 of the module docstring: the outcome recorded or `DEFERRED`, with the write of a claimed one; (None,
    None) when another process holds the row or it is no longer the Ready the pass read."""
    found = connection.execute(outside_ready.HELD, (pending[0],)).fetchone()
    if found is None:
        return None, None
    row = outside_ready.kept_of(found)
    if row.ready_outcome is not None or row.ready_operation != pending[1] or row.ready_head is None:
        return None, None
    outcome, facts = _decided(connection, row, now, writer), outside_ready.fresh(row, now)
    if outcome == DEFERRED or (outcome == CLAIMED and facts is None):
        return DEFERRED, None
    connection.execute(OUTCOME, (outcome, now, row.id, row.ready_operation))
    if outcome != CLAIMED or facts is None:
        return outcome, None
    detail = {"node_id": facts.get("node_id")}
    return outcome, live.Write(row.repo, row.number, "", row.ready_head, "ready", detail, org=row.org_id)


def _reverted(write: live.Write, head: str, writer: live.OrgWriters) -> str:
    """Put the pull request back to draft at once when GitHub marked another head ready (step 2)."""
    try:
        writer.write(replace(write, kind="draft_hold", head_sha=head))
    except live.WriteRefused as refused:
        return f"refused:revert_{refused.code}"[:64]
    except Exception:  # any other error of the way back is recorded and never stops the pass
        LOG.exception("records.outside_write repo=%s number=%d: the way back failed", write.repo, write.number)
        return "revert_failed"
    return "reverted"


def _carried_out(write: live.Write, writer: live.OrgWriters) -> str:
    """Step 2 of the module docstring, outside every transaction: the outcome of the write."""
    try:
        head = writer.write(write)
    except live.WriteRefused as refused:
        return f"refused:{refused.code}"
    except Exception:  # an error the writer did not name is recorded as `failed` and never stops the pass
        LOG.exception("records.outside_write repo=%s number=%d failed", write.repo, write.number)
        return "failed"
    if not isinstance(head, str):
        return UNCONFIRMED  # GitHub named no head: the next read is compared once (step 4)
    if head != write.head_sha:
        return _reverted(write, head, writer)
    return "done"


def _one(pool: Any, pending: Any, now: datetime, writer: live.OrgWriters) -> str:
    """Steps 1 to 3 of the module docstring for one waiting Ready; the name it is counted by."""
    try:
        with transaction(pool) as connection:
            outcome, write = _claim(connection, pending, now, writer)
        if write is not None:
            outcome = _carried_out(write, writer)
            with transaction(pool) as connection:
                connection.execute(OUTCOME, (outcome, now, pending[0], pending[1]))
    except Exception:  # one Ready's failure is logged and never stops the others; a claim is never run again
        LOG.exception("records.outside_write row=%s failed", pending[0])
        outcome = "error"
    return "locked" if outcome is None else outcome


def _compared(row: outside_ready.Kept) -> tuple[str, str | None]:
    """Step 4 of the module docstring: the outcome of the comparison of a Ready GitHub answered without its head with
    the read after it, and the head to put back to draft for `REVERTING`."""
    facts = row.facts
    draft, head = (None, None) if facts is None else (facts.get("draft"), facts.get("head_sha"))
    if draft is True:
        return UNWRITTEN, None
    if draft is not False or not isinstance(head, str):
        return STALE, None
    if head == row.ready_head:
        return "done", None
    hold = None if facts is None else facts.get("ready_hold")
    ready = hold.get("ready") if isinstance(hold, Mapping) else None
    if isinstance(ready, Mapping) and ready.get("by") == "hub":
        return REVERTING, head  # the hub's own App took the newer head out of draft: no unreviewed head leaves draft
    return STALE, None  # a person or another app took it out of draft: the hub never undoes that


def _compare_claim(
    connection: Any, pending: Any, now: datetime, writer: live.OrgWriters
) -> tuple[str | None, live.Write | None]:
    """Step 4 for a held row: the outcome recorded or `DEFERRED`, with the way back to draft of `REVERTING`; (None,
    None) when another process holds the row or it is no longer the comparison the pass read."""
    found = connection.execute(outside_ready.HELD, (pending[0],)).fetchone()
    if found is None:
        return None, None
    row = outside_ready.kept_of(found)
    if row.ready_outcome != COMPARE or row.ready_operation != pending[1]:
        return None, None
    outcome, head = _compared(row) if _ours(connection, row) else (STALE, None)
    if outcome == REVERTING and writer.writer_of(row.org_id) is None:
        return DEFERRED, None
    connection.execute(OUTCOME, (outcome, now, row.id, row.ready_operation))
    if outcome != REVERTING or head is None or row.facts is None:
        return outcome, None
    detail = {"node_id": row.facts.get("node_id")}
    return outcome, live.Write(row.repo, row.number, "", head, "draft_hold", detail, org=row.org_id)


def _compare_one(pool: Any, pending: Any, now: datetime, writer: live.OrgWriters) -> str:
    """Step 4 for one comparison; the name it is counted by. `REVERTING` is never run again, as a claim."""
    try:
        with transaction(pool) as connection:
            outcome, write = _compare_claim(connection, pending, now, writer)
        if write is not None:
            outcome = _reverted(write, write.head_sha, writer)
            with transaction(pool) as connection:
                connection.execute(OUTCOME, (outcome, now, pending[0], pending[1]))
    except Exception:  # one comparison's failure is logged and never stops the others
        LOG.exception("records.outside_write compare row=%s failed", pending[0])
        outcome = "error"
    return "locked" if outcome is None else outcome


def run_pass(pool: Any, now: datetime, writer: live.OrgWriters) -> dict[str, int]:
    """One pass (module docstring): the waiting Readies (`PENDING`), then the comparisons (`COMPARED`); the count of
    each outcome."""
    with transaction(pool) as connection:
        rows = connection.execute(PENDING, (LIMIT,)).fetchall()
        compared = connection.execute(COMPARED, (LIMIT,)).fetchall()
    counted: dict[str, int] = {}
    for pending in rows:
        name = _one(pool, pending, now, writer)
        counted[name] = counted.get(name, 0) + 1
    for pending in compared:
        name = _compare_one(pool, pending, now, writer)
        counted[name] = counted.get(name, 0) + 1
    if counted:
        LOG.info("records.outside_write %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass while the hub acts outside the core repositories (module docstring); off, nothing."""
    if not outside_read.acting_in(context):
        return {}
    return run_pass(context.pool, context.clock(), live.WRITER[0])


JOBS = (Job("records.outside_write", INTERVAL_SECONDS, sweep, initial_delay_seconds=INTERVAL_SECONDS),)
