"""`workgroup.merge_constraints` (ADR-1316 D-7): the hub cannot merge for a workgroup, because it keeps no current
merge constraints of the workgroup's newest settings event.

Such a workgroup's merges all wait (`constraints_unjudged`) or are refused (`merge_criteria`) until a person publishes
the constraints or saves the settings again, so every admin of the organization is told, at most once per workgroup,
settings event and cause: a dispute needs another repair than the stale event before it. The row is content-free like
every notification: `wg_id` names the workgroup and `ref` = `<cause>:<scope_seq of the settings event>` (`reference`)
the cause, `stale` or `disputed` (`TOLD`). A workgroup without settings event and publication (`unpublished`) alarms
nobody: nothing was lost, and every merge that waits for it says so.

Two ways lead here:

- **At once** (`told_now`, called by `PUT /v1/workgroups/{wg}/merge-constraints` after its transaction): a publication
  was refused because its sender wrote the newest settings event neither themselves nor through their connected agent
  (`not_settings_author`), the event is an agent's that names no digest of its constraints
  (`settings_event_unbound`), its constraints are not those the event names (`constraints_not_of_event`) or
  publications of one event differ (`constraints_mismatch`). A publication for an event that is not the newest
  (`settings_stale`) alarms nobody: the save that overtook it publishes its own.
- **By the hub's own pass** (`overdue`, called by `automerge.hubdecide.sweep`): the save whose publication never came,
  whether a merge waits for it or not, and what the first way lost to a restart. Every normal save is `stale` for the
  moment between its event and its publication, so the pass takes only a state that lasts longer than `GRACE`. It reads
  one indexed statement over the stored states (`_UNTOLD`, `hub.wg_merge_constraints_state`).

Both only queue the work on the notification worker (`agent_hub.notifications.signals.queue`), which locks the stored
state and reads it again in a transaction of its own (`rule`): constraints repaired meanwhile alarm nobody, an outcome
the caller rolls back tells nothing untrue, and `told_seq`, written with the notifications, lets no second pass and no
other process tell the same cause again. The trigger that stores a dispute clears `told_seq` in the same transaction
(migration `20270101124100_merge_constraints_dispute_told`), and an event once disputed stays so, so its dispute is told
once as well. A notification already written stays when the constraints are current again, like every other one: the
notifications have no state "resolved".
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.mergepolicy import kept

if TYPE_CHECKING:
    from agent_hub.notifications.rules import Notification

LOG = logging.getLogger("agent_hub.notifications")
Connection = psycopg.Connection[Any]
KIND = "workgroup.merge_constraints"
TOLD = (kept.STALE, kept.DISPUTED)
"""The causes the admins are told of."""
GRACE = timedelta(seconds=60)
"""How long constraints may stay not current before the pass alarms (`overdue`): the client that saved the settings
publishes them with its next request."""
PER_PASS = 50
"""The most workgroups one pass tells of, the longest waiting first; the next pass (`hubdecide.SWEEP_SECONDS`) takes the
next ones."""
_UNTOLD = (
    "SELECT wg_id FROM hub.wg_merge_constraints_state WHERE state <> 'current' AND told_seq IS DISTINCT FROM newest_seq"
    " AND since < %s ORDER BY since LIMIT %s"
)
"""The workgroups whose admins were not told of the newest settings event's present state: the partial index
`wg_merge_constraints_state_untold`, which holds only them."""
_STATE = "SELECT state, newest_seq, told_seq FROM hub.wg_merge_constraints_state WHERE wg_id = %s FOR UPDATE"
_TOLD = "UPDATE hub.wg_merge_constraints_state SET told_seq = %s WHERE wg_id = %s"
_ADMINS = (
    "SELECT w.org_id, m.principal_id FROM hub.wg w JOIN hub.org_member m ON m.org_id = w.org_id"
    " AND m.kind = 'user' AND m.role = 'admin' AND m.removed_seq IS NULL WHERE w.id = %s ORDER BY m.principal_id"
)
"""The admins of the workgroup's organization."""


def reference(cause: str, scope_seq: int) -> str:
    """`<cause>:<scope_seq>` (split again by `agent_hub.notifications.view`)."""
    return f"{cause}:{scope_seq}"


def rule(connection: Connection, wg: UUID, now: datetime) -> list[Notification]:
    """`workgroup.merge_constraints` to the admins of the workgroup's organization by what the hub keeps now, unless
    they were told of this state of the newest settings event already (module docstring)."""
    from agent_hub.notifications.rules import _write  # noqa: PLC0415 - `rules` reaches this module through its imports

    found = connection.execute(_STATE, (wg,)).fetchone()
    if found is None or found[0] not in TOLD or found[1] == found[2]:
        return []
    ref = reference(str(found[0]), int(found[1]))
    written: list[Notification] = []
    for org, admin in connection.execute(_ADMINS, (wg,)).fetchall():
        written += _write(connection, admin, KIND, now, org_id=org, wg_id=wg, ref=ref)
    connection.execute(_TOLD, (found[1], wg))
    return written


def _work(context: Any, wg: UUID) -> None:
    from agent_hub.notifications.rules import publish_rows  # noqa: PLC0415 - as in `rule`

    with transaction(context.pool) as connection:
        rows = rule(connection, wg, context.clock())
    if rows:
        LOG.warning("merge constraints wg=%s are not current: %d admins told", wg, len(rows))
    publish_rows(rows, context.pool)


def told_now(wg: UUID) -> None:
    """Tell the admins at once unless the constraints are current again (module docstring). After the commit."""
    from agent_hub.notifications import signals  # noqa: PLC0415 - as in `rule`

    signals.queue(lambda context: _work(context, wg))


def overdue(pool: Any, now: datetime) -> int:
    """Tell the admins of every workgroup whose constraints are not current for longer than `GRACE` (module docstring),
    at most `PER_PASS`; how many workgroups were queued."""
    with transaction(pool) as connection:
        found = connection.execute(_UNTOLD, (now - GRACE, PER_PASS)).fetchall()
    for (wg,) in found:
        told_now(cast(UUID, wg))
    return len(found)
