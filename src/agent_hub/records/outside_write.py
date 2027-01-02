"""The hub marks a pull request outside the core repositories ready (docs/platform/pull-request-records.md, "The hub
acts outside the core repositories"): the job `records.outside_write`, behind the switch `pull_records_outside_hub`
(`outside_read.acting`); off, it reads and writes nothing.

Check H3e marks a Ready it accepted on the row of `hub.pull_record_pull` (`outside_ready.MARK`), and the pass itself
first marks the hub's own one on each finished draft (`_order`, `agent_hub.records.outside_own`), which no session asks
for. A stored read, a review record, a check and a change of a link or a role wake the job after their commit
(`outside_hold.wake_ready`); its interval of `INTERVAL_SECONDS` is the safety net. One pass then reads such rows that
wait for their outcome, the oldest first, in pages of `LIMIT` (`PENDING`, partial index `pull_record_pull_ready_due`;
`in_pages`: rows that go on waiting hold back none behind them), and carries each out at most once, as `prflow.ready`
carries out the hub's Ready of the core repositories:

1. In a first transaction the row is held by its primary key without waiting (`outside_ready.HELD`, `SKIP LOCKED`: a
   row another process holds is left to it) and revalidated: still the Ready the pass read (its operation) without an
   outcome. A Ready older than `store.LIVE_WINDOW` is `expired`; one of a repository the organization lists now, or one
   the installation no longer reaches (`outside_ready.reached`, the process's scope from memory), is `stale`, and so
   is one whose fresh read names the pull request out of draft already (#2549: someone else marked it ready, so the
   hub's Ready has nothing left to do and never waits for it). While the process's scope is not built or does not know
   the repositories of the row's account yet (`github_access.Scope.decides`, right after a start of the hub) it waits
   instead of deciding on an empty or incomplete scope. While the organization's writer is not available
   (`live.WRITER`, registered by the hub's start, `prflow.ready_writer`) it waits. The hub's newest read and the records
   are asked again (`outside_ready.reason`, for the account the session acted as; for the hub's own Ready its further
   conditions too, `outside_own.refused`): a read that is not fresh or does not read waits for the reader's next one,
   also where the session asked without a fresh read, any other refusal is `stale`. Then it is claimed (`claimed`)
   with the node ID of that read.
2. Outside every transaction the organization's writer marks it ready (`live.Write` of kind `ready`), so no call holds a
   row or a lock a request waits for (ADR-1191 section 3). GitHub's answer names the head it marked: when that is
   another head than the decided one, a push came between the read and the write, and the writer puts the pull request
   back to draft at once (`draft_hold`, ADR-1298: no unreviewed head leaves draft) - `reverted`, or
   `refused:revert_<code>` and `revert_failed` when that way back fails. An answer without the head is `UNCONFIRMED`
   (#2549): the write may have marked a newer head ready, so the next read is compared once (step 4). So is an error
   the writer does not name, which may come after the write (Review 1 of #2549, as `prflow.ready` compensates an
   unclear outcome).
3. A second transaction records the outcome: `done`, `reverted`, `unconfirmed` or `refused:<code>`; a refusal is
   audited once, a refused Ready also shown on the pull request's page (`settle`), and never tried again by itself.
4. The comparison, as `prflow.ready` compares an answer without its head with the reader's head: the first read that
   started after the outcome `UNCONFIRMED` turns it into `COMPARE` (`outside_read.WRITE`). A pass reads such rows in
   the same pages (`COMPARED`, partial index `pull_record_pull_compare`), holds each as in step 1 and decides it from
   that read (`_compared`): the decided head out of draft is `done`, a draft is `unwritten`; a newer head out of draft
   that the hub's own App took out of draft last (`ready_hold.ready.by` `hub`) is put back to draft as in step 2
   (`reverting`, then `reverted`, `refused:revert_<code>` or `revert_failed`), and one a person or another app took out
   of draft is `stale` - the hub never undoes someone else's Ready. While the writer is not available, or the scope is
   not built (step 1), it waits.

A claimed row is never run again, unless the writer sent nothing because GitHub's answer on the installation stopped
deciding on its repository after the claim (`live.SCOPE_UNKNOWN`, ADR-2842): it then has no outcome and waits. A claim
whose outcome a stopped hub never recorded is settled by a later pass after `STUCK` (`SETTLE`): `claimed` becomes
`UNCONFIRMED` and is compared with the next read (step 4), `REVERTING` becomes `revert_failed`. A session's new Ready
never replaces a Ready the writer has not settled (`outside_ready.IN_FLIGHT`).
Statements: `SETTLE`, `outside_own.CANDIDATES` with `outside_own.ALLOWED` and `outside_ready.MARK` per draft, or
`outside_ready.DUE_NOW` for one that lacks only a fresh read, `PENDING`, `COMPARED`, `outside_ready.HELD`,
`outside.LISTED`, `OWNERS`, `OUTCOME` and `REFUSED_BY` (the row by its primary key), and `outside_hold.MOVED` at the
end of a row's transactions, whose hold is announced after the commit.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

from agent_hub import github_access
from agent_hub.audit.chain import AuditRow, append_audit, wait_audit_lock
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.prflow import live, store
from agent_hub.records import outside, outside_hold, outside_merge, outside_own, outside_read, outside_ready
from agent_hub.records import store as records

LOG = logging.getLogger("agent_hub.records")
INTERVAL_SECONDS = 10.0
SPACING_SECONDS = 1.0
"""The least time between the beginnings of two passes: the reads of one pass of the reader wake the job one by one."""
LIMIT = 20
"""The rows of one page of the waiting Readies (`PENDING`) and of the comparisons (`COMPARED`), and the most of each one
pass gives an outcome (`in_pages`)."""
PAGES = 10
"""The most pages one pass reads (`in_pages`), as `prflow.live`: a pass still ends while many rows wait."""
START: tuple[datetime, UUID] = (datetime.min.replace(tzinfo=UTC), UUID(int=0))
"""The position before every row (time, `id`), where a pass starts to read."""
CLAIMED, DEFERRED, STALE, EXPIRED = "claimed", "deferred", "stale", "expired"
UNCONFIRMED, COMPARE = outside_read.UNCONFIRMED, outside_read.COMPARE
REVERTING, UNWRITTEN = "reverting", "unwritten"
PENDING: LiteralString = (
    "SELECT id, ready_operation, ready_at FROM hub.pull_record_pull"
    " WHERE ready_head IS NOT NULL AND ready_outcome IS NULL AND (ready_at, id) > (%s, %s)"
    " ORDER BY ready_at, id LIMIT %s"
)
"""The next page of the Readies that wait for their outcome after a position, the oldest first (one range of
`pull_record_pull_ready_due`)."""
COMPARED: LiteralString = (
    "SELECT id, ready_operation, ready_at FROM hub.pull_record_pull"
    " WHERE ready_outcome = 'compare' AND (ready_at, id) > (%s, %s) ORDER BY ready_at, id LIMIT %s"
)
"""The next page of the Readies GitHub answered without their head whose later read waits for the comparison (step 4,
one range of `pull_record_pull_compare`)."""
OUTCOME: LiteralString = (
    "UPDATE hub.pull_record_pull SET ready_outcome = %s, updated_at = %s WHERE id = %s AND ready_operation = %s"
)
"""The outcome of exactly the Ready the pass read, on the row by its primary key."""
STUCK = timedelta(minutes=15)
"""How long a Ready may stay `claimed` or `REVERTING` after the row's last change before a pass settles it (`SETTLE`):
far beyond the writer's calls, each bounded by `pulls.github_app.TIMEOUT_SECONDS`, so only a claim a stopped hub left
behind is that old (Review 2 of #2549)."""
ORDERED, LEFT = "ordered", "left"
"""The names of a draft the pass marked for the hub's own Ready and of one it left (`_order`)."""
UNSETTLED = "unsettled"
"""The count of the claims a pass settled (`SETTLE`)."""
SETTLE: LiteralString = (
    "UPDATE hub.pull_record_pull SET ready_outcome = CASE ready_outcome WHEN 'claimed' THEN 'unconfirmed'"
    " ELSE 'revert_failed' END, updated_at = %(now)s WHERE id IN (SELECT id FROM hub.pull_record_pull"
    " WHERE ready_outcome IN ('claimed', 'reverting') AND updated_at < %(before)s ORDER BY updated_at, id"
    " LIMIT %(limit)s FOR NO KEY UPDATE SKIP LOCKED) RETURNING id"
)
"""At most `LIMIT` Readies a stopped hub left `claimed` or `REVERTING` for longer than `STUCK` (one range of
`pull_record_pull_ready_claimed`): a claimed one may have been written, so it is `UNCONFIRMED` and compared with the
next read (step 4), as `prflow.ready` closes a stuck claim with the unclear compensation; a way back to draft that did
not end is `revert_failed`. So no such row stays busy for the reader for ever."""


REFUSED = "refused:"
"""The start of the outcome of a write GitHub or the writer refused."""
REVERT = "revert_"
"""The start of the code of a refused way back to draft (`_reverted`): `refused:revert_<code>`."""
REVERT_REFUSED = "revert_refused"
"""The reason such a refusal is audited with: GitHub marked a newer head ready, and the writer could not put the pull
request back to draft. It is no refused Ready, so the page does not name it as one (`outside_hold`)."""
AUDIT = "pr.merge_held"
OWNERS: LiteralString = "SELECT org_id, wg_id, task_id, repo, number FROM hub.pull_record_pull WHERE id = %s"
"""Whose pull request a row is, by its primary key: read in the claim of a write (`owner_of`), so its refusal is
audited for the one it was sent for, whatever the row names by then."""
REFUSED_BY: LiteralString = "UPDATE hub.pull_record_pull SET refused_by = %s, by_person = %s WHERE id = %s"
"""The two parts of who can merge after the refusal the row keeps (`outside_merge.merger`), by its primary key."""


def owner_of(connection: Any, row_id: Any) -> tuple[Any, ...]:
    """The organization, workgroup, task, repository and number of the held row (`OWNERS`)."""
    return tuple(connection.execute(OWNERS, (row_id,)).fetchone())


def settle(
    connection: Any,
    statement: LiteralString,
    row: tuple[Any, Any],
    outcome: str | None,
    hold: str,
    *,
    now: datetime,
    owner: tuple[Any, ...],
) -> None:
    """Keep `outcome` of the write of `row` (the row's `id` and the key of the write) with `statement` (`OUTCOME`, here
    or of `outside_light`), as the first statements of its transaction. A refusal (`refused:<code>`) is audited with it
    as `pr.merge_held` on the pull request, with the reason `<hold>:<code>` (`records.store.READY_REFUSED`,
    `LIGHT_REFUSED`) or `revert_refused:<code>`: once per write, which is never sent again, so a repository the App may
    not write to is named instead of tried again. `owner` is the one the write was claimed for (`owner_of`), so a
    refusal is audited also when the row meanwhile waits for another write; only the row then keeps nothing of it. The
    row keeps the same one who can merge (`outside_merge.merger_at`, `REFUSED_BY`), and its trigger the hold the page
    shows (`outside_hold`).

    For a refusal the audit lock comes before the row: a registration holds the audit lock when it writes the row, so
    the other order could end in a deadlock that loses the refusal. Who can merge is read after it as well: a setting or
    a role holds it while it changes that, so what it wrote before is in the audit and on the row."""
    if outcome is None or not outcome.startswith(REFUSED):
        connection.execute(statement, (outcome, now, *row))
        return
    code = outcome.removeprefix(REFUSED)
    if code.startswith(REVERT):
        hold, code = REVERT_REFUSED, code.removeprefix(REVERT)
    org, wg, task, repo, number = owner
    wait_audit_lock(connection)
    found = outside_merge.merger_at(connection, org, repo, number, f"held:{hold}")
    merged_by, kept, person = ("person", "person", False) if found is None else found
    if connection.execute(statement, (outcome, now, *row)).rowcount:
        connection.execute(REFUSED_BY, (kept, person, row[0]))
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=AUDIT,
            result="ok",
            org_id=org,
            wg_id=wg,
            task_id=task,
            target_kind="pull_record_pull",
            target_id=str(row[0]),
            detail={"number": int(number), "reason": f"{hold}:{code}"[:59], "merged_by": merged_by},
        ),
    )


def _ours(connection: Any, row: outside_ready.Kept) -> bool | None:
    """The row is still one the hub acts for: its installation reaches it (`outside_ready.reached`, from memory) and the
    organization does not list it (`outside.LISTED`). None while the process's scope is not built or GitHub has not
    named the repositories of the installation of its account yet (`Scope.decides`, right after a start of the hub):
    nothing is decided on an empty or incomplete scope (Review 1 of #2549, ADR-2842)."""
    scope = github_access.process_scope()
    seen = None if scope is None else scope.seen()  # both questions of one answer of GitHub
    if seen is None or not seen.decides(row.repo):
        return None
    if not outside_ready.reached(seen, row.org_id, row.repo):
        return False
    return outside.listed(connection, row.org_id, row.repo) is None


def _scoped(connection: Any, row: outside_ready.Kept, now: datetime) -> str | None:
    """`DEFERRED` while the scope is not built, `STALE` for a row the hub no longer acts for or one out of draft
    already (step 1); None when the Ready still applies."""
    ours = _ours(connection, row)
    if ours is None:
        return DEFERRED  # the scope is not built yet: wait for it
    if not ours:
        return STALE  # out of the installation's reach, or listed since: the core repositories' path decides it
    facts = outside_ready.fresh(row, now)
    # out of draft already (#2549): nothing left to do, and nothing to wait for
    return STALE if facts is not None and facts.get("draft") is False else None


def _decided(connection: Any, row: outside_ready.Kept, now: datetime, writer: live.OrgWriters) -> str:
    """Step 1 of the module docstring for a held row: `EXPIRED`, `STALE`, `DEFERRED` or `CLAIMED`."""
    if row.ready_at is None or row.ready_at <= now - store.LIVE_WINDOW:
        return EXPIRED
    scoped = _scoped(connection, row, now)
    if scoped is not None:
        return scoped
    if writer.writer_of(row.org_id) is None:
        return DEFERRED
    head, task = str(row.ready_head), row.task_id
    found = outside_ready.reason(row, head_sha=head, task=task, own=row.ready_actor, now=now)
    if found is None and outside_own.attempt(row):
        found = outside_own.refused(connection, row, now)
    if found == outside_ready.FACTS_UNAVAILABLE:
        return DEFERRED
    return CLAIMED if found is None else STALE


def _order(pool: Any, pending: Any, now: datetime, writer: live.OrgWriters) -> str:
    """Mark the hub's own Ready of one finished draft (`outside_own`): `ORDERED`, or `LEFT` while a condition is open,
    the writer or GitHub's answer on the installation is missing, or another process holds the row. A draft that lacks
    only a fresh read is left as well, and its row is due for the reader's next pass (`outside_own.unread`). It waits
    for no row, and a failure is logged and never stops the pass."""
    try:
        with outside_hold.announced(pool) as connection:
            found = connection.execute(outside_ready.HELD, (pending[0],)).fetchone()
            row = None if found is None else outside_ready.kept_of(found)
            if row is None or not outside_own.due(row, now) or writer.writer_of(row.org_id) is None:
                return LEFT
            if _ours(connection, row) is not True:
                return LEFT
            refused = outside_own.refused(connection, row, now)
            if refused == outside_ready.FACTS_UNAVAILABLE and outside_own.unread(connection, row, now):
                outside_ready.due_now(connection, row, refused, now)
            if refused is not None:
                return LEFT
            return ORDERED if outside_own.ask(connection, row, now) else LEFT
    except Exception:
        LOG.exception("records.outside_write order row=%s failed", pending[0])
        return LEFT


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
        if refused.code == live.SCOPE_UNKNOWN:
            return UNCONFIRMED  # nothing was sent and nothing refused: the next read is compared again (step 4)
        return f"refused:revert_{refused.code}"[:64]
    except Exception:  # any other error of the way back is recorded and never stops the pass
        LOG.exception("records.outside_write repo=%s number=%d: the way back failed", write.repo, write.number)
        return "revert_failed"
    return "reverted"


def _carried_out(write: live.Write, writer: live.OrgWriters) -> str:
    """Step 2 of the module docstring, outside every transaction: the outcome of the write; `DEFERRED` when GitHub's
    answer on the installation no longer decides on the repository, so nothing was sent and the row waits again."""
    try:
        head = writer.write(write)
    except live.WriteRefused as refused:
        return DEFERRED if refused.code == live.SCOPE_UNKNOWN else f"refused:{refused.code}"
    except Exception:  # an error the writer did not name may come after the write: compared with the next read
        LOG.exception("records.outside_write repo=%s number=%d failed", write.repo, write.number)
        return UNCONFIRMED  # as `prflow.ready` compensates an unclear outcome (`_reverted` with `unsure`), step 4
    if not isinstance(head, str):
        return UNCONFIRMED  # GitHub named no head: the next read is compared once (step 4)
    if head != write.head_sha:
        return _reverted(write, head, writer)
    return "done"


def _one(pool: Any, pending: Any, now: datetime, writer: live.OrgWriters) -> str:
    """Steps 1 to 3 of the module docstring for one waiting Ready; the name it is counted by."""
    try:
        with outside_hold.announced(pool) as connection:
            outcome, write = _claim(connection, pending, now, writer)
            owner = () if write is None else owner_of(connection, pending[0])
        if write is not None:
            outcome = _carried_out(write, writer)
            key = (pending[0], pending[1])
            with outside_hold.announced(pool) as connection:  # `DEFERRED` has no outcome: a later pass takes it again
                kept = None if outcome == DEFERRED else outcome
                settle(connection, OUTCOME, key, kept, records.READY_REFUSED, now=now, owner=owner)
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
    ours = _ours(connection, row)
    if ours is None:
        return DEFERRED, None  # the scope is not built yet: a needed way back to draft is never dropped for it
    outcome, head = _compared(row) if ours else (STALE, None)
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
        with outside_hold.announced(pool) as connection:
            outcome, write = _compare_claim(connection, pending, now, writer)
            owner = () if write is None else owner_of(connection, pending[0])
        if write is not None:
            outcome = _reverted(write, write.head_sha, writer)
            key = (pending[0], pending[1])
            with outside_hold.announced(pool) as connection:
                settle(connection, OUTCOME, key, outcome, records.READY_REFUSED, now=now, owner=owner)
    except Exception:  # one comparison's failure is logged and never stops the others
        LOG.exception("records.outside_write compare row=%s failed", pending[0])
        outcome = "error"
    return "locked" if outcome is None else outcome


def in_pages(
    pool: Any,
    statement: LiteralString,
    limit: int,
    carry: Callable[[Any], str],
    *,
    waits: tuple[str, ...],
    counted: dict[str, int],
    start: tuple[datetime, UUID] = START,
) -> None:
    """Carry out each row of `statement` (`id` first, its time last) with `carry` and count the name it answers. The
    next page is read while the page was full, at most `PAGES` pages, and it ends once `limit` rows got another name
    than those of `waits`: rows that go on waiting, for example of an account GitHub did not answer for (ADR-2842), hold
    back none behind them in those pages. It reads from the position `start` on. No transaction stays open while `carry`
    runs."""
    after, handled = start, 0
    for _ in range(PAGES):
        with transaction(pool) as connection:
            rows = connection.execute(statement, (*after, limit)).fetchall()
        for row in rows:
            name = carry(row)
            counted[name] = counted.get(name, 0) + 1
            handled += name not in waits
            if handled >= limit:
                return
        if len(rows) < limit:
            return
        after = (rows[-1][-1], rows[-1][0])


def run_pass(pool: Any, now: datetime, writer: live.OrgWriters) -> dict[str, int]:
    """One pass (module docstring): the stuck claims (`SETTLE`), the hub's own Readies of the finished drafts
    (`_order`), the waiting Readies (`PENDING`), those among them, then the comparisons (`COMPARED`); the count of each
    outcome."""
    with transaction(pool) as connection:
        settled = connection.execute(SETTLE, {"now": now, "before": now - STUCK, "limit": LIMIT}).fetchall()
    counted: dict[str, int] = {UNSETTLED: len(settled)} if settled else {}
    ordered: dict[str, int] = {}
    oldest = now - outside_ready.FRESH
    drafts, left = outside_own.CANDIDATES, (LEFT,)
    first = (oldest, UUID(int=0))  # the drafts that can be marked now come first, however many older reads there are
    in_pages(pool, drafts, LIMIT, lambda row: _order(pool, row, now, writer), waits=left, counted=ordered, start=first)

    def older(row: Any) -> str:  # its read decides nothing any more: a new one is ordered where only that is missing
        return _order(pool, row, now, writer) if row[1] <= oldest else LEFT

    in_pages(pool, drafts, LIMIT, older, waits=left, counted=ordered)
    if ORDERED in ordered:  # a draft left out is looked at again each pass, so it is no news
        counted[ORDERED] = ordered[ORDERED]
    waits = (DEFERRED, "locked")
    in_pages(pool, PENDING, LIMIT, lambda row: _one(pool, row, now, writer), waits=waits, counted=counted)
    in_pages(pool, COMPARED, LIMIT, lambda row: _compare_one(pool, row, now, writer), waits=waits, counted=counted)
    if counted:
        LOG.info("records.outside_write %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass while the hub acts outside the core repositories (module docstring); off, nothing."""
    if not outside_read.acting_in(context):
        return {}
    return run_pass(context.pool, context.clock(), live.WRITER[0])


JOBS = (
    Job(
        outside_hold.WRITE_JOB,
        INTERVAL_SECONDS,
        sweep,
        initial_delay_seconds=INTERVAL_SECONDS,
        wakeable=True,
        spacing_seconds=SPACING_SECONDS,
    ),
)
