"""The outcomes of covered links booked from the hub's own state (ADR-1316 work package P8, second slice; migration
`MIGRATION`).

The first slice compares the hub's outcome of every covered link with the booked one (`agent_hub.tasks.hub_outcomes`,
`hub.pr_link_outcome_compare`, the daily counts of `hub.pr_link_outcome_compare_day`). This slice books it: while the
switch `pr_outcomes_book` of `src/agent_hub/features.json` is on, the comparison's pass books the hub's outcome of each
covered link of an open task whose kind is not `same` (`book`, `hub_outcomes.bookable`: never over a booked merge the
hub does not show; only from a current reader's row, `hub_outcomes.current`), at most `hub_outcomes.BOOK_MAX` tried a
pass. The comparison keeps running
beside it: booking runs inside its pass, which the switch `pr_outcomes_book` runs by itself, also while
`pr_outcomes_compare` is off. While the switch is off nothing is booked here and the device's report books
the outcome as before (`agent_hub.tasks.completion.report`), the fallback.

**One booking** (`book`, a transaction of its own; the lock order of `completion.report` and `completion.
settle_watched`: the link's row, the audit lock, then the task row; `agent_hub.contexts.same`, "Lock order"):

- the link and its own task are locked and the link read again under the locks; a closed task (also the closed task of a
  link an open task adopted) is not booked, nor a link whose outcome the hub may no longer book
  (`hub_outcomes.bookable`:
  meanwhile the same, or a merge the hub does not show), nor one booked otherwise since the pass decided (a device's
  report in between, `hub_outcomes` "Current": the pass books only from a reader's row current against the booking);
- the link takes the hub's outcome at GitHub's time (`merged_at`, `closed_at`), or no outcome for a pull request the hub
  shows open again (a reopen); `outcome_seen_at` keeps the time the hub first saw the same outcome, else the time of
  the booking;
- a change of the outcome is audited `pr.outcome {epoch, outcome}` with the hub as actor, as the watch's booking is; a
  new time of the same outcome is not (the outcome did not change);
- the link's booking is kept (`hub.pr_link_outcome_booking`, its history in `hub.row_history`);
- a merge a device reports waits for that device's review facts, as the watch's merge does (`obligations.observe` with
  unread facts, ADR-1153), unless the hub itself read both reviews of the merged head as clean (ADR-4681); any other
  review facts at the merged head stay the device's until the next slice;
- the rule of the task is applied (`completion.complete_if_done`) and its frame marked when it stays open.

**The device's report beside it** (`completion.report`, while the switch is on): a link the hub has booked keeps the
hub's outcome while it stays covered; a device's item for it is not written then, and each such item is counted per UTC
day as `agrees` (the same outcome at the same second) or `differs` (`hub.pr_link_outcome_report_day`), so a disagreeing
report is counted, not silently overwritten. A link the hub has not booked yet takes the device's report as before,
and so does a booked link once the comparison's pass wrote that it left coverage
(`hub.pr_link_outcome_compare.covered` false, `completion._HELD`): the hub books nothing for it any more. A merge the
hub booked is never replaced.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.contexts import same
from agent_hub.contexts.store import mark_frame
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import lock_task
from agent_hub.tasks import completion, obligations
from agent_hub.tasks.hub_outcomes import Key, Outcome, bookable

Connection = psycopg.Connection[Any]
MIGRATION = "20261223171153_pr_outcome_booking"
"""The migration of the booking's tables."""

_LOCKED = (
    f"SELECT l.session_id, t.org_id, t.state, l.outcome, l.outcome_at, {obligations.HUB_OUTCOME}"
    " FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id WHERE l.wg_id = %s AND l.epoch = %s AND l.tag = %s"
)
"""The link again under its task's lock: its session, organization, task state, booked outcome, and whether no device
reports it (`obligations.HUB_OUTCOME`)."""
_BOOK = (
    "UPDATE hub.pr_link SET outcome = %(outcome)s, outcome_at = %(at)s, outcome_seen_at = CASE"
    " WHEN %(outcome)s::text IS NULL THEN NULL WHEN outcome IS NOT DISTINCT FROM %(outcome)s::text"
    " THEN outcome_seen_at ELSE %(now)s END WHERE wg_id = %(wg)s AND epoch = %(epoch)s AND tag = %(tag)s"
)
"""The hub's outcome on the link (module docstring, "One booking")."""
_KEEP = (
    "INSERT INTO hub.pr_link_outcome_booking (wg_id, epoch, tag, outcome, outcome_at, booked_at)"
    " VALUES (%(wg)s, %(epoch)s, %(tag)s, %(outcome)s, %(at)s, %(now)s) ON CONFLICT (wg_id, epoch, tag)"
    " DO UPDATE SET outcome = EXCLUDED.outcome, outcome_at = EXCLUDED.outcome_at, booked_at = EXCLUDED.booked_at"
)
"""The link's booking by the hub, which the device's report leaves alone while the link stays covered (module
docstring)."""


def book(
    connection: Connection, key: Key, hub: Outcome, now: datetime, effects: Effects, *, over: Outcome | None = None
) -> bool:
    """Book the hub's outcome `hub` of the link `key` (module docstring, "One booking"); whether it was booked. `over`:
    the booked outcome the pass decided over (`hub_outcomes.Decision.over`); a link booked otherwise since is not
    booked."""
    found = same.hold_rows(connection, [key]).fetchone()  # and the link's own task as it stays until the commit
    if found is None:
        return False
    task_id = cast(UUID, found[0])
    lock_task(connection, task_id)
    row = connection.execute(_LOCKED, key).fetchone()
    if row is None:
        return False
    session_id, org_id, state, outcome, at, unreported = row
    if state == "closed" or not bookable(hub, (outcome, at)) or (over is not None and over != (outcome, at)):
        return False
    wg_id, epoch, tag = key
    values = {"outcome": hub[0], "at": hub[1], "now": now, "wg": wg_id, "epoch": epoch, "tag": tag}
    connection.execute(_BOOK, values)
    connection.execute(_KEEP, values)
    if outcome != hub[0]:
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="hub",
                action=completion.OUTCOME_AUDIT,
                result="ok",
                org_id=org_id,
                wg_id=wg_id,
                task_id=task_id,
                session_id=session_id,
                target_kind="pr_link",
                target_id=tag,
                detail={"epoch": epoch, "outcome": hub[0] or "open"},
            ),
        )
        if hub[0] == "merged" and not unreported:
            # ADR-1153: the device that reports the link reads the review facts at the merged head; until they arrive
            # the merge keeps its task open - the absence of facts is never taken as clean reviews
            merged = obligations.Link(org_id, wg_id, task_id, epoch, tag)
            obligations.observe(connection, merged, obligations.UNKNOWN, now)
    verdict = completion.complete_if_done(connection, task_id, now, effects)
    if verdict.state != completion.COMPLETED:
        mark_frame(connection, effects, task_id)
    return True
