"""`workgroup.merge_constraints` (ADR-1316 D-7): the hub cannot merge for a workgroup, because it keeps no current
merge constraints of the workgroup's newest settings event.

Such a workgroup's merges all wait (`constraints_unjudged`) or are refused (`merge_criteria`) until a person publishes
the constraints or saves the settings again, so every admin of the organization is told, at most once per workgroup and
settings event, whatever its causes. The row is content-free like every notification: `wg_id` names the workgroup and
`ref` = `<cause>:<scope_seq of the settings event>` (`reference`) the cause, `stale` or `disputed` (`TOLD`). A
workgroup without settings event and publication (`unpublished`) alarms nobody: nothing was lost, and every merge that
waits for it says so.

Told by an occurrence, never by a timer:

- **At once** (`told_now`, called by `PUT /v1/workgroups/{wg}/merge-constraints` after its transaction): a publication
  was refused because its sender wrote the newest settings event neither themselves nor through their connected agent
  (`not_settings_author`), or publications of one event differ and the constraints are disputed. A publication for an
  event that is not the newest (`settings_stale`) alarms nobody: the save that overtook it publishes its own.
- **At the first merge that waits or is refused for it** (`noticed`, called where `automerge.store`,
  `automerge.unlinked` and `merging.executor` read the cause): the save whose publication never came. Every normal save
  is `stale` for the moment between its event and its publication, so a merge decided in that moment alarms nobody
  (`GRACE`): the waiting merge is decided again, and the alarm comes then if the publication still did not. That needs
  no further event: the hub's own pass (`automerge.hubdecide.sweep`) decides a waiting pull request again after
  `hubdecide.TRIED_SECONDS`, one without a link after `unlinked.LEFT_SECONDS`.

Neither costs the request or the pass a statement: both only queue the work on the notification worker
(`agent_hub.notifications.signals.queue`), which reads the state again in a transaction of its own, so constraints
repaired meanwhile alarm nobody, and an outcome the caller rolls back tells nothing untrue.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.mergepolicy import kept
from agent_hub.mergepolicy.constraints import Cause, causes

if TYPE_CHECKING:
    from agent_hub.notifications.rules import Notification

LOG = logging.getLogger("agent_hub.notifications")
Connection = psycopg.Connection[Any]
KIND = "workgroup.merge_constraints"
TOLD = (kept.STALE, kept.DISPUTED)
"""The causes the admins are told of."""
GRACE = timedelta(seconds=60)
"""How long after the hub received a settings event a merge that waits for its constraints alarms nobody (`noticed`):
the client that saved the settings publishes them with its next request."""
_SEEN: dict[UUID, int] = {}
"""The settings event (`scope_seq`) of each workgroup whose admins were told, as this process knows it: a workgroup
whose merges keep waiting queues no work again. A miss costs one keyed read of the worker (`_ADMINS`)."""
_SEEN_LOCK = threading.Lock()
_ADMINS = (
    "SELECT w.org_id, m.principal_id FROM hub.wg w JOIN hub.org_member m ON m.org_id = w.org_id"
    " AND m.kind = 'user' AND m.role = 'admin' AND m.removed_seq IS NULL WHERE w.id = %(wg)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.notification n WHERE n.kind = 'workgroup.merge_constraints'"
    " AND n.recipient_id = m.principal_id AND n.wg_id = w.id AND n.ref = ANY(%(refs)s::text[]))"
    " ORDER BY m.principal_id"
)
"""The admins of the workgroup's organization not told of the settings event yet, whatever its cause was then (index
`notification_merge_constraints`)."""


def reference(cause: str, scope_seq: int) -> str:
    """`<cause>:<scope_seq>` (split again by `agent_hub.notifications.view`)."""
    return f"{cause}:{scope_seq}"


def rule(connection: Connection, wg: UUID, now: datetime) -> list[Notification]:
    """`workgroup.merge_constraints` to the admins who were not told of the newest settings event (module docstring),
    by what the hub keeps now."""
    from agent_hub.notifications.rules import _write  # noqa: PLC0415 - `rules` reaches this module through its imports

    found = causes(connection, [wg])[wg]
    if found.state not in TOLD:
        return []
    refs = [reference(cause, found.scope_seq) for cause in TOLD]
    written: list[Notification] = []
    for org, admin in connection.execute(_ADMINS, {"wg": wg, "refs": refs}).fetchall():
        ref = reference(found.state, found.scope_seq)
        written += _write(connection, admin, KIND, now, org_id=org, wg_id=wg, ref=ref)
    with _SEEN_LOCK:
        _SEEN[wg] = found.scope_seq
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


def noticed(wg: UUID, cause: Cause, now: datetime) -> None:
    """A merge of the workgroup waits or was refused for `cause` (module docstring): memory only, no statement."""
    if cause.state not in TOLD or (cause.received_at is not None and now - cause.received_at < GRACE):
        return
    with _SEEN_LOCK:
        if _SEEN.get(wg) == cause.scope_seq:
            return
    told_now(wg)
