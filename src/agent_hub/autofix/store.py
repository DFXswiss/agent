"""The hub's orders to fix a merge conflict of a linked pull request as priority 1 (ADR-1088; 03-api.md section 6.1;
feature `auto_fix_conflicts`).

The conflict watch of ADR-608 (`agent_hub.contexts.watch`) stays the source: a conflict counts only when the watching
device reports `conflict` with its key, after its own merge of the current base tip confirmed it; `checking` is never a
conflict. On top of it, while the feature is on, the hub decides here, in the transaction of the report:

- **The responsible task** (`Link.responsible`, ADR-1088 section 3 and decision 1): the link's own task while it is
  open (`link_task`), else the task of the newest `pushed` or `rebased` involvement row of the link's epoch and tag if
  that task is open (`last_pusher`), else none (`none`). No further fallback. Under the switch the watching task of a
  closed task's link is that task when there is one (`watcher_sql`), so the responsible task's device reads, reports and
  hands the fix. A closed task's link with neither an open responsible task nor a watching task of ADR-608 is assigned
  for reading only (`read_only`, decision 2) to the device of the closed task's newest main session while the task's
  owner still writes in the workgroup (`READ_ONLY_SQL`); its confirmed conflict is the one `no_task` report.
- **In effect** (`Link.effective`): the setting of the link is `on` (no row: `on`, `hub.pr_link_auto_fix`), its task
  or a watching task is open, the pull request has no outcome and the watch has not reported it `merged`.
- **The order** (`decide`): a `conflict` of the responsible watching task on a writable branch makes an order
  (`hub.pr_link_fix`, state `ordered`, priority 1) unless an order of the same conflict key exists that no `clean` read
  cleared, an order of the same head is open (`ordered`, `handed`), or - for the same head - the newest order that was
  taken was taken less than `SAME_HEAD_S` ago, its turn has not ended, or the task waits for a person's answer
  (decision 4). An open order not handed yet of another head is `superseded` by the new one.
- **Blocked** (`_block`): no responsible task (`no_task`, bound to the link's own task) or a branch the task cannot
  write (the device's facts) makes a row `blocked` with its reason, once per link, head and reason; a person is told
  once (`pr.conflict_unfixable`, `_notify`) - the task's assignee, else its owner (decision 3).
- **Outcomes** (`_outcome`): `handed`, `taken` (counts as told for ADR-608), `outdated`, `lost` (the order is ordered
  again for the next session) and `refused` (the order ends `lost` with the guest's code).
- **Wake** (`wake`, decision 5): a task whose newest main session ended while its order is `ordered` is started like a
  person's prompt would start it (reason `prompts.CONFLICT_FIX_REASON`), also after a person's stop or a failure HOT-51
  would not retry, at most once per link and head; then the order is `blocked` with `wake_failed`.
- **Clean** clears every order of the link (`cleared_at`) and outdates an open one; `merged` and `closed` outdate an
  open one; an order not handed yet of a link whose auto-fix is no longer in effect is outdated.
- **Retry until known** (`AGAIN_S`): a report `checking` with reason `pending` of a link in effect is answered with
  `again_s` 15, 30 and 60 for the first three in a row (`hub.pr_link_watch.pending_reads`), then none.

Everything is audited `pr.auto_fix {epoch, event, order_id, reason, code}` on the order's task and counted as
`agent_auto_fix_total{event}` after the commit (`count`). The hub deletes nothing (E-66): an order ends by its state, a
setting changes in place.
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.features import AUTO_FIX_CONFLICTS, Switches
from agent_hub.notifications import work as notices
from agent_hub.orgs import rights
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
Key = tuple[str, int, str]
"""A link: `(wg_id, epoch, tag)`."""
LOG = logging.getLogger("agent_hub.autofix")
FEATURE = AUTO_FIX_CONFLICTS
AUDIT = "pr.auto_fix"
AUDIT_SETTING = "pr.auto_fix_setting"
AUDIT_RECHECK = "pr.recheck"
NOTIFICATION = "pr.conflict_unfixable"
HINT = "pr_watch_now"
ON, OFF = "on", "off"
ORDERED, HANDED, TAKEN, OUTDATED, SUPERSEDED, LOST, BLOCKED = (
    "ordered",
    "handed",
    "taken",
    "outdated",
    "superseded",
    "lost",
    "blocked",
)
STATES = (ORDERED, HANDED, TAKEN, OUTDATED, SUPERSEDED, LOST, BLOCKED)
"""The states of a row of `hub.pr_link_fix` (`contracts/enums/auto-fix-states.json`)."""
OPEN = (ORDERED, HANDED)
SHOWN = (ORDERED, HANDED, TAKEN, BLOCKED)
"""The states a link shows of its newest row while no `clean` read cleared it; any other shows `idle`."""
IDLE = "idle"
UNWRITABLE = ("fork_unwritable", "branch_protected", "repo_not_allowed", "identity", "not_connected")
NO_TASK, WAKE_FAILED = "no_task", "wake_failed"
REASONS = (*UNWRITABLE, NO_TASK, WAKE_FAILED)
"""`contracts/enums/auto-fix-reasons.json`."""
OUTCOMES = ("handed", "taken", "outdated", "lost", "refused")
EVENTS = (ORDERED, HANDED, TAKEN, OUTDATED, SUPERSEDED, LOST, BLOCKED, "started", "notified")
PRIORITY = 1
SAME_HEAD_S = 3600
"""For the same head, a new order only when the newest order taken was ordered at least this long ago (decision 4)."""
HINT_GAP_S = 30
"""At most one hint `pr_watch_now` per device in this many seconds after pushes to a base (ADR-1088 section 2)."""
AGAIN_S = (15, 30, 60)
"""`again_s` for the first three reports in a row of `checking` with reason `pending` (ADR-1088 section 2)."""
PUSHER_ROLES = ("pushed", "rebased")
TURN_ENDED = ("idle", "suspended", "failed", "stopped")
"""Session states that end the turn that took an order (`hub.session_transition`)."""
WAITING_PERSON = "(SELECT 1 FROM hub.task_attention a WHERE a.task_id = %s AND a.category = 'needs_decision'"
WAITING_PERSON += " AND a.reason IN ('question', 'approval'))"
"""The task waits for a person's answer: its attention record names an open `human.question` or `human.approval`."""
METRIC = "agent_auto_fix_total"
COUNTS: Counter[str] = Counter()
_lock = threading.Lock()


def enabled(switches: Switches | None) -> bool:
    """Whether the feature is on for the hub of `switches` (None: a caller without switches, off)."""
    return switches is not None and switches.enabled(FEATURE)


def count(event: str) -> None:
    """Count one event of `agent_auto_fix_total` after the commit (the log line and the process counter, as
    `agent_hub.automerge.metrics`)."""
    with _lock:
        COUNTS[event] += 1
    LOG.info("metric %s event=%s", METRIC, event)


def pusher_sql(link: str) -> str:
    """SQL of the task of the newest `pushed` or `rebased` involvement row of the link `link` (an alias of
    `hub.pr_link`), null without one."""
    roles = ", ".join(f"'{role}'" for role in PUSHER_ROLES)
    return (
        f"(SELECT p.task_id FROM hub.pr_involvement p WHERE p.wg_id = {link}.wg_id AND p.epoch = {link}.epoch"
        f" AND p.tag = {link}.tag AND p.role IN ({roles}) ORDER BY p.at DESC, p.id DESC LIMIT 1)"
    )


def watcher_sql(link: str) -> str:
    """The condition on an involvement row `i` that makes the watching task of a closed task's link the open task of
    rule 2 when there is one (module docstring); without one any row of ADR-608's choice stays."""
    pusher = pusher_sql(link)
    return (
        f" AND (i.task_id = {pusher} OR NOT EXISTS (SELECT 1 FROM hub.task pt WHERE pt.id = {pusher}"
        " AND pt.state <> 'closed'))"
    )


def setting_sql(link: str) -> str:
    """SQL of the setting of the link `link` (`on` without a row)."""
    return (
        f"COALESCE((SELECT s.setting FROM hub.pr_link_auto_fix s WHERE s.wg_id = {link}.wg_id"
        f" AND s.epoch = {link}.epoch AND s.tag = {link}.tag), 'on')"
    )


READ_ONLY_SQL = (
    "(t.state = 'closed' AND i.task_id IS NULL AND l.outcome IS NULL AND w.state IS DISTINCT FROM 'merged'"
    " AND {setting} = 'on' AND NOT EXISTS (SELECT 1 FROM hub.pr_involvement ro JOIN hub.task rt ON rt.id = ro.task_id"
    " WHERE ro.wg_id = l.wg_id AND ro.epoch = l.epoch AND ro.tag = l.tag AND rt.state <> 'closed')"
    " AND EXISTS (SELECT 1 FROM hub.wg_access a JOIN hub.wg g ON g.id = a.wg_id JOIN hub.org_member m"
    " ON m.org_id = g.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL WHERE a.wg_id = l.wg_id"
    " AND a.user_id = t.owner_id AND a.revoked_seq IS NULL AND a.access = 'write' AND g.archived_seq IS NULL))"
).format(setting=setting_sql("l"))
"""A closed task's link assigned for reading only (decision 2), over `hub.pr_link l`, its `hub.task t`, the watching
row `i` of `contexts.watch` and `hub.pr_link_watch w`: no outcome, not reported merged, auto-fix `on`, no open task took
part in it, and the task's owner still writes in the workgroup (an active member with `write` on a live workgroup)."""


@dataclass(frozen=True)
class Facts:
    """`auto_fix.facts` of a report item (ADR-1088 section 5)."""

    head_key: str
    writable: bool
    unwritable: str | None
    sealed_step: str | None


@dataclass(frozen=True)
class Outcome:
    """`auto_fix.outcome` of a report item."""

    id: UUID
    outcome: str
    session_id: UUID | None
    code: str | None


@dataclass(frozen=True)
class Report:
    """`auto_fix` of a report item."""

    facts: Facts | None
    outcome: Outcome | None


@dataclass(frozen=True)
class Reporter:
    """Who reported (the device and the newest main session of the watching task), the watching task, its state and
    whether the link is assigned for reading only."""

    device: UUID
    session_id: UUID
    session_state: str
    task_id: UUID
    task_open: bool
    read_only: bool = False


@dataclass(frozen=True)
class Link:
    """What the hub decides auto-fix of one link by."""

    key: Key
    org_id: UUID
    task_id: UUID
    task_open: bool
    pusher: UUID | None
    pusher_open: bool
    adopted: bool
    setting: str
    ended: bool

    @property
    def responsible(self) -> tuple[UUID | None, str]:
        """The responsible task and its case (module docstring)."""
        if self.task_open:
            return self.task_id, "link_task"
        if self.pusher is not None and self.pusher_open:
            return self.pusher, "last_pusher"
        return None, "none"

    @property
    def effective(self) -> bool:
        """Auto-fix is in effect for the link (the switch is the caller's)."""
        return self.setting == ON and (self.task_open or self.adopted) and not self.ended


@dataclass(frozen=True)
class Order:
    """A row of `hub.pr_link_fix`."""

    id: UUID
    task_id: UUID
    conflict_key: str
    head_key: str | None
    state: str
    reason: str | None
    session_id: UUID | None
    started_session_id: UUID | None
    sealed_step: str | None
    ordered_at: datetime
    taken_at: datetime | None
    cleared_at: datetime | None
    notified_at: datetime | None


_ORDER_COLUMNS = (
    "id, task_id, conflict_key, head_key, state, reason, session_id, started_session_id, sealed_step, ordered_at,"
    " taken_at, cleared_at, notified_at"
)
_SCAN = "SELECT * FROM unnest(%s::uuid[], %s::int[], %s::text[])"


def _keys(keys: list[Key]) -> tuple[list[str], list[int], list[str]]:
    return [key[0] for key in keys], [key[1] for key in keys], [key[2] for key in keys]


def _links_sql() -> str:
    from agent_hub.contexts.watch import WORKING_ROLES  # noqa: PLC0415 - the watch imports this module

    roles = ", ".join(f"'{role}'" for role in WORKING_ROLES)
    return (
        "SELECT l.wg_id, l.epoch, l.tag, t.org_id, l.task_id, t.state <> 'closed', p.task_id,"
        " COALESCE(pt.state <> 'closed', false), EXISTS (SELECT 1 FROM hub.pr_involvement i JOIN hub.task it"
        " ON it.id = i.task_id WHERE i.wg_id = l.wg_id AND i.epoch = l.epoch AND i.tag = l.tag"
        f" AND it.state <> 'closed' AND i.role IN ({roles})), {setting_sql('l')},"
        " l.outcome IS NOT NULL OR w.state IS NOT DISTINCT FROM 'merged'"
        f" FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id LEFT JOIN LATERAL (SELECT {pusher_sql('l')}"
        " AS task_id) p ON true LEFT JOIN hub.task pt ON pt.id = p.task_id"
        " LEFT JOIN hub.pr_link_watch w ON w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag"
        f" WHERE (l.wg_id, l.epoch, l.tag) IN ({_SCAN})"
    )


def links(connection: Connection, keys: Iterable[Key]) -> dict[Key, Link]:
    """The facts of each known link of `keys`."""
    wanted = list(dict.fromkeys(keys))
    if not wanted:
        return {}
    rows = connection.execute(_links_sql(), _keys(wanted)).fetchall()
    found: dict[Key, Link] = {}
    for row in rows:
        key = (str(row[0]), row[1], row[2])
        found[key] = Link(key, row[3], row[4], bool(row[5]), row[6], bool(row[7]), bool(row[8]), row[9], bool(row[10]))
    return found


def _orders(connection: Connection, key: Key, *, lock: bool = False) -> list[Order]:
    """The rows of the link, newest first."""
    rows = connection.execute(
        f"SELECT {_ORDER_COLUMNS} FROM hub.pr_link_fix WHERE wg_id = %s AND epoch = %s AND tag = %s"
        f" ORDER BY ordered_at DESC, id DESC{' FOR UPDATE' if lock else ''}",
        key,
    ).fetchall()
    return [Order(*row) for row in rows]


def _newest(connection: Connection, keys: list[Key]) -> dict[Key, tuple[Order, datetime | None]]:
    """The newest row of each link and the time of its newest order (not a blocked row)."""
    if not keys:
        return {}
    rows = connection.execute(
        f"SELECT DISTINCT ON (f.wg_id, f.epoch, f.tag) f.wg_id, f.epoch, f.tag, {_columns('f')},"
        " (SELECT max(o.ordered_at) FROM hub.pr_link_fix o WHERE o.wg_id = f.wg_id AND o.epoch = f.epoch"
        " AND o.tag = f.tag AND o.state <> 'blocked') FROM hub.pr_link_fix f"
        f" WHERE (f.wg_id, f.epoch, f.tag) IN ({_SCAN}) ORDER BY f.wg_id, f.epoch, f.tag, f.ordered_at DESC, f.id DESC",
        _keys(keys),
    ).fetchall()
    return {(str(row[0]), row[1], row[2]): (Order(*row[3:16]), row[16]) for row in rows}


def _columns(alias: str) -> str:
    return ", ".join(f"{alias}.{column.strip()}" for column in _ORDER_COLUMNS.split(","))


def _state(order: Order | None) -> str:
    if order is None or order.state not in SHOWN or order.cleared_at is not None:
        return IDLE
    return order.state


def _view(link: Link, newest: tuple[Order, datetime | None] | None) -> dict[str, Any]:
    order = None if newest is None else newest[0]
    state = _state(order)
    blocked = state == BLOCKED and order is not None
    return {
        "setting": link.setting,
        "effective": link.effective,
        "state": state,
        "reason": order.reason if blocked and order is not None else None,
        "last_ordered_at": None if newest is None or newest[1] is None else format_time(newest[1]),
        "order": None
        if order is None
        else {"id": str(order.id), "state": order.state, "at": format_time(order.ordered_at)},
        "step": (
            {"task_id": str(order.task_id), "sealed": order.sealed_step}
            if blocked and order is not None and order.sealed_step is not None
            else None
        ),
    }


def views(connection: Connection, wg_id: UUID | str, keys: Iterable[tuple[int, str]]) -> dict[tuple[int, str], Any]:
    """`auto_fix` of each link `(epoch, tag)` of the workgroup (`api/objects.json#/$defs/pr_link_auto_fix`): the link
    reads and the frame `pr_watch` while the feature is on."""
    wanted = [(str(wg_id), epoch, tag) for epoch, tag in keys]
    found = links(connection, wanted)
    newest = _newest(connection, list(found))
    return {(key[1], key[2]): _view(link, newest.get(key)) for key, link in found.items()}


def _wire(order: Order) -> dict[str, Any]:
    """An open order as the device carries it out (`auto_fix_order`)."""
    return {
        "id": str(order.id),
        "conflict_key": order.conflict_key,
        "head_key": order.head_key,
        "priority": PRIORITY,
        "state": order.state,
    }


def _open_for(orders: list[Order], task_id: UUID) -> Order | None:
    """The newest open order of the watching task `task_id`."""
    return next((order for order in orders if order.state in OPEN and order.task_id == task_id), None)


def assignments(connection: Connection, items: Iterable[tuple[Key, UUID, bool]]) -> dict[Key, dict[str, Any]]:
    """`auto_fix` of the assignment items `(link, watching task, read_only)` (`auto_fix_assignment`): only for a link
    in effect and for a link assigned for reading only."""
    wanted = list(items)
    found = links(connection, (key for key, _task, _read_only in wanted))
    answers: dict[Key, dict[str, Any]] = {}
    for key, task_id, read_only in wanted:
        link = found.get(key)
        if link is None or not (read_only or link.effective):
            continue
        order = None if read_only else _open_for(_orders(connection, key), task_id)
        answers[key] = {
            "in_effect": link.effective and not read_only,
            "read_only": read_only,
            "responsible": link.responsible[1],
            "order": None if order is None else _wire(order),
        }
    return answers


def _audit(
    connection: Connection,
    link: Link,
    order: Order,
    actor: tuple[str, UUID | None, UUID | None],
    event: str,
    *,
    now: datetime,
    code: str | None = None,
) -> None:
    """`pr.auto_fix` on the order's task (actor `(kind, id, device)`; target the link)."""
    kind, actor_id, device = actor
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=kind,
            actor_id=actor_id,
            action=AUDIT,
            result="ok",
            org_id=link.org_id,
            wg_id=UUID(link.key[0]),
            task_id=order.task_id,
            session_id=order.session_id,
            device_id=device,
            target_kind="pr_link",
            target_id=link.key[2],
            detail={
                "epoch": link.key[1],
                "event": event,
                "order_id": str(order.id),
                "reason": order.reason if event in (BLOCKED, "notified") else None,
                "code": code,
            },
        ),
    )


def _set(connection: Connection, order: Order, **values: Any) -> Order:
    """Update the row (`values` by column) and return it as stored."""
    names = ", ".join(f"{name} = %s" for name in values)
    row = connection.execute(
        f"UPDATE hub.pr_link_fix SET {names} WHERE id = %s RETURNING {_ORDER_COLUMNS}", (*values.values(), order.id)
    ).fetchone()
    return Order(*cast(tuple[Any, ...], row))


def _insert(connection: Connection, key: Key, values: dict[str, Any], now: datetime) -> Order:
    order_id = UUID(uuid7(int(now.timestamp() * 1000)))
    row = connection.execute(
        "INSERT INTO hub.pr_link_fix (id, wg_id, epoch, tag, task_id, conflict_key, head_key, state, reason,"
        " sealed_step, ordered_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        f" RETURNING {_ORDER_COLUMNS}",
        (
            order_id,
            *key,
            values["task_id"],
            values["conflict_key"],
            values["head_key"],
            values["state"],
            values.get("reason"),
            values.get("sealed_step"),
            now,
        ),
    ).fetchone()
    return Order(*cast(tuple[Any, ...], row))


@dataclass
class Decision:
    """The state of one report item's decision: the link, who acts, the events audited (counted after the commit)."""

    connection: Connection
    link: Link
    actor: tuple[str, UUID | None, UUID | None]
    now: datetime
    switches: Switches
    effects: Effects
    events: list[str]

    def audit(self, order: Order, event: str, code: str | None = None) -> None:
        _audit(self.connection, self.link, order, self.actor, event, now=self.now, code=code)
        self.events.append(event)


def _end(decision: Decision, orders: list[Order], states: tuple[str, ...], into: str) -> None:
    """End the orders of the link in `states` as `into` (`outdated`, `superseded`), audited."""
    for order in orders:
        if order.state in states:
            decision.audit(_set(decision.connection, order, state=into, ended_at=decision.now), into)


def _notify(decision: Decision, order: Order) -> None:
    """Tell a person of a blocked row once per link, head and reason (`pr.conflict_unfixable`): the task's assignee,
    else its owner (the task the row names); `notified_at` is set also when the person reads no more."""
    connection, now = decision.connection, decision.now
    told = connection.execute(
        "SELECT 1 FROM hub.pr_link_fix WHERE wg_id = %s AND epoch = %s AND tag = %s AND state = 'blocked'"
        " AND reason = %s AND head_key IS NOT DISTINCT FROM %s AND notified_at IS NOT NULL",
        (*decision.link.key, order.reason, order.head_key),
    ).fetchone()
    if told is not None:
        return
    row = connection.execute(
        "SELECT id, org_id, wg_id, owner_id, state, state_reason, assignee_id FROM hub.task WHERE id = %s",
        (order.task_id,),
    ).fetchone()
    task = TaskRow(*cast(tuple[Any, ...], row)[:6])
    recipient = cast(UUID, cast(tuple[Any, ...], row)[6] or task.owner_id)
    ref = f"{order.reason}:{order.id}:"
    if notices.notify(connection, decision.switches, NOTIFICATION, task, [recipient], actor=None, now=now, ref=ref):
        notices.announce(decision.effects, task.id, now)
    decision.audit(_set(connection, order, notified_at=now), "notified")


def _block(decision: Decision, values: dict[str, Any]) -> None:
    """A conflict the hub cannot order (module docstring, "Blocked"): one row per link, head and reason."""
    connection, key = decision.connection, decision.link.key
    found = connection.execute(
        "SELECT 1 FROM hub.pr_link_fix WHERE wg_id = %s AND epoch = %s AND tag = %s AND state = 'blocked'"
        " AND reason = %s AND head_key IS NOT DISTINCT FROM %s",
        (*key, values["reason"], values["head_key"]),
    ).fetchone()
    if found is not None:
        return
    order = _insert(connection, key, {**values, "state": BLOCKED}, decision.now)
    decision.audit(order, BLOCKED)
    _notify(decision, order)


def _turn_ended(connection: Connection, order: Order) -> bool:
    """The turn that took the order ended: its session went to a state that ends a turn after it took it."""
    found = connection.execute(
        "SELECT 1 FROM hub.session_transition WHERE session_id = %s AND at >= %s AND state = ANY(%s) LIMIT 1",
        (order.session_id, order.taken_at, list(TURN_ENDED)),
    ).fetchone()
    return found is not None


def _may_order(decision: Decision, orders: list[Order], conflict_key: str, head_key: str, task_id: UUID) -> bool:
    """No repeats (module docstring, "The order"; decision 4)."""
    made = [order for order in orders if order.state != BLOCKED]
    if any(order.conflict_key == conflict_key and order.cleared_at is None for order in made):
        return False
    same = [order for order in made if order.head_key == head_key]
    if any(order.state in OPEN for order in same):
        return False
    taken = next((order for order in same if order.taken_at is not None), None)
    if taken is None:
        return True
    connection = decision.connection
    if taken.ordered_at > decision.now - timedelta(seconds=SAME_HEAD_S) or not _turn_ended(connection, taken):
        return False
    return connection.execute(f"SELECT EXISTS {WAITING_PERSON}", (task_id,)).fetchone() == (False,)


def _conflict(decision: Decision, item: Any, reporter: Reporter, facts: Facts | None) -> None:
    """The order or the blocked row of a confirmed conflict (module docstring)."""
    link, key = decision.link, item.conflict_key
    task_id, _case = link.responsible
    head = None if facts is None else facts.head_key
    if task_id is None:
        _block(decision, {"task_id": link.task_id, "conflict_key": key, "head_key": head, "reason": NO_TASK})
        return
    if facts is None or task_id != reporter.task_id:
        return  # nothing measured, or a watching task that is not the responsible one: nothing to decide
    if not facts.writable:
        reason = facts.unwritable if facts.unwritable in UNWRITABLE else "identity"
        step = facts.sealed_step
        _block(
            decision, {"task_id": task_id, "conflict_key": key, "head_key": head, "reason": reason, "sealed_step": step}
        )
        return
    orders = _orders(decision.connection, link.key, lock=True)
    if not _may_order(decision, orders, key, facts.head_key, task_id):
        return
    _end(decision, [order for order in orders if order.head_key != facts.head_key], (ORDERED,), SUPERSEDED)
    order = _insert(
        decision.connection,
        link.key,
        {"task_id": task_id, "conflict_key": key, "head_key": facts.head_key, "state": ORDERED},
        decision.now,
    )
    decision.audit(order, ORDERED)


def _outcome(decision: Decision, outcome: Outcome, reporter: Reporter) -> None:
    """The outcome of an order of the link the device carried out or dropped (module docstring, "Outcomes"); an
    outcome of an order that is not open, or of another link, changes nothing."""
    connection = decision.connection
    orders = _orders(connection, decision.link.key, lock=True)
    order = next((found for found in orders if found.id == outcome.id and found.state in OPEN), None)
    if order is None:
        return
    now = decision.now
    if outcome.outcome == "handed" and order.state == ORDERED:
        decision.audit(_set(connection, order, state=HANDED, session_id=outcome.session_id, handed_at=now), HANDED)
    elif outcome.outcome == "taken":
        session = outcome.session_id or order.session_id or reporter.session_id
        taken = _set(connection, order, state=TAKEN, session_id=session, taken_at=now, handed_at=now)
        decision.audit(taken, TAKEN)
        # a taken order counts as told (ADR-608): `untold` and `blocked/conflict_untold` see it
        connection.execute(
            "UPDATE hub.pr_link_watch SET told_key = %s, told_at = %s, told_session_id = %s WHERE wg_id = %s"
            " AND epoch = %s AND tag = %s AND state = 'conflict' AND conflict_key = %s",
            (order.conflict_key, now, session, *decision.link.key, order.conflict_key),
        )
    elif outcome.outcome == "outdated":
        decision.audit(_set(connection, order, state=OUTDATED, ended_at=now), OUTDATED)
    elif outcome.outcome == "lost":
        # the session ended before its agent took it: ordered again, for the next session (wake)
        decision.audit(_set(connection, order, state=ORDERED, session_id=None, handed_at=None), LOST)
    elif outcome.outcome == "refused":
        decision.audit(_set(connection, order, state=LOST, ended_at=now), LOST, outcome.code)


def _pending(connection: Connection, item: Any, effective: bool) -> int | None:
    """`again_s` of the item, and the count of reports in a row of `checking` with reason `pending`."""
    key = (item.wg_id, item.epoch, item.tag)
    if not (effective and item.state == "checking" and item.reason == "pending"):
        connection.execute(
            "UPDATE hub.pr_link_watch SET pending_reads = 0 WHERE wg_id = %s AND epoch = %s AND tag = %s"
            " AND pending_reads <> 0",
            key,
        )
        return None
    row = connection.execute(
        "UPDATE hub.pr_link_watch SET pending_reads = pending_reads + 1 WHERE wg_id = %s AND epoch = %s AND tag = %s"
        " RETURNING pending_reads",
        key,
    ).fetchone()
    reads = 0 if row is None else int(row[0])
    return AGAIN_S[reads - 1] if 1 <= reads <= len(AGAIN_S) else None


def decide(
    connection: Connection,
    item: Any,
    report: Report | None,
    reporter: Reporter,
    *,
    switches: Switches,
    now: datetime,
    effects: Effects,
    wake_allowed: bool,
    online_seconds: int,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Decide auto-fix of one report item of `contexts.watch.report` after its merge state was kept (module docstring):
    the answer's `auto_fix` (None for a link whose assignment carried none) and the events audited."""
    key: Key = (item.wg_id, item.epoch, item.tag)
    link = links(connection, [key]).get(key)
    if link is None:  # pragma: no cover - the watch found the link in this transaction
        return None, []
    decision = Decision(connection, link, ("device", reporter.device, reporter.device), now, switches, effects, [])
    effective = link.effective and not reporter.read_only
    if report is not None and report.outcome is not None and not reporter.read_only:
        _outcome(decision, report.outcome, reporter)
    orders = _orders(connection, key, lock=True)
    if item.state == "clean":
        connection.execute(
            "UPDATE hub.pr_link_fix SET cleared_at = %s WHERE wg_id = %s AND epoch = %s AND tag = %s"
            " AND cleared_at IS NULL",
            (now, *key),
        )
    if item.state in ("clean", "merged", "closed"):
        _end(decision, orders, OPEN, OUTDATED)
    elif not effective:
        _end(decision, orders, (ORDERED,), OUTDATED)  # switched off per link, or no longer in effect
    if item.state == "conflict" and (effective or reporter.read_only):
        _conflict(decision, item, reporter, None if report is None else report.facts)
    again = _pending(connection, item, effective) if reporter.task_open else None
    if wake_allowed and effective:
        wake(decision, reporter, online_seconds=online_seconds)
    if not (effective or reporter.read_only):
        return None, decision.events
    orders = _orders(connection, key)
    order = _open_for(orders, reporter.task_id)
    shown = _view(link, _newest(connection, [key]).get(key))
    answer = {
        "state": shown["state"],
        "reason": shown["reason"],
        "order": None if order is None or reporter.read_only else _wire(order),
        "again_s": again,
    }
    return answer, decision.events


def wake(decision: Decision, reporter: Reporter, *, online_seconds: int) -> None:
    """Start the watching task whose newest main session ended while its order is `ordered` (module docstring,
    "Wake"); at most once per link and head, then the order is `blocked` with `wake_failed` and told once."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the watch imports this module
    from agent_hub.sessions.derive import ENDING, STOPPING  # noqa: PLC0415 - as the watch
    from agent_hub.sessions.taskstate import lock_task  # noqa: PLC0415 - as the watch

    connection, link = decision.connection, decision.link
    if reporter.session_state not in ENDING or reporter.session_state == STOPPING:
        return
    orders = _orders(connection, link.key, lock=True)
    order = next((found for found in orders if found.state == ORDERED and found.task_id == reporter.task_id), None)
    if order is None:
        return
    if any(found.started_session_id is not None and found.head_key == order.head_key for found in orders):
        blocked = _set(decision.connection, order, state=BLOCKED, reason=WAKE_FAILED, ended_at=decision.now)
        decision.audit(blocked, BLOCKED)
        _notify(decision, blocked)
        return
    if not watch._task_free(connection, reporter.task_id, "UPDATE"):
        return  # another writer holds the task row: the next report or the sweep wakes it
    task = cast(TaskRow, lock_task(connection, reporter.task_id))
    newest = connection.execute(watch.NEWEST_MAIN.format(task="%s"), (task.id,)).fetchone()
    if task.state == "closed" or newest is None or newest[0] != reporter.session_id or newest[1] not in ENDING:
        return
    if newest[1] == STOPPING:  # pragma: no cover - the reporter's state said otherwise in this transaction
        return
    from agent_hub.sessions.prompts import CONFLICT_FIX_REASON  # noqa: PLC0415 - sessions import this area

    watch._start(
        connection,
        task,
        now=decision.now,
        online_seconds=online_seconds,
        effects=decision.effects,
        reason=CONFLICT_FIX_REASON,
    )
    started = connection.execute(watch.NEWEST_MAIN.format(task="%s"), (task.id,)).fetchone()
    decision.audit(_set(connection, order, started_session_id=cast(tuple[Any, ...], started)[0]), "started")


def lock_audit(connection: Connection) -> None:
    """The audit lock, taken before any row of the decision (the order of `contexts.watch._lock`)."""
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))


def set_setting(
    connection: Connection,
    user: UUID,
    link: tuple[UUID, int, str],
    *,
    setting: str,
    now: datetime,
    session: bool,
    switches: Switches,
) -> dict[str, Any]:
    """`PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-fix` (a person with `wg:write`; ADR-1088 section 7): the
    setting replaces the previous one in place; `off` outdates an open order not handed yet (a handed one runs to its
    end). The same setting changes nothing. A session's request is `403 forbidden`; an unknown link `404`."""
    wg, epoch, tag = link
    rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
    found = connection.execute(
        "SELECT task_id FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s FOR KEY SHARE", (wg, epoch, tag)
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    if session:
        raise HubError("forbidden")
    lock_audit(connection)
    key: Key = (str(wg), epoch, tag)
    stored = connection.execute(
        "SELECT setting FROM hub.pr_link_auto_fix WHERE wg_id = %s AND epoch = %s AND tag = %s FOR UPDATE", key
    ).fetchone()
    current = links(connection, [key])[key]  # the link exists: its row is held above
    if (ON if stored is None else stored[0]) == setting:
        unchanged()
        return _view_of(connection, link)
    connection.execute(
        "INSERT INTO hub.pr_link_auto_fix (wg_id, epoch, tag, setting, set_by, set_at) VALUES (%s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET setting = EXCLUDED.setting, set_by = EXCLUDED.set_by,"
        " set_at = EXCLUDED.set_at",
        (*key, setting, user, now),
    )
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT_SETTING,
            result="ok",
            org_id=current.org_id,
            wg_id=wg,
            task_id=current.task_id,
            target_kind="pr_link",
            target_id=tag,
            detail={"epoch": epoch, "setting": setting},
        ),
    )
    if setting == OFF:
        decision = Decision(connection, current, ("user", user, None), now, switches, Effects(), [])
        _end(decision, _orders(connection, key, lock=True), (ORDERED,), OUTDATED)
    return _view_of(connection, link)


def _view_of(connection: Connection, link: tuple[UUID, int, str]) -> dict[str, Any]:
    """`auto_fix` of one known link."""
    wg, epoch, tag = link
    return cast(dict[str, Any], views(connection, wg, [(epoch, tag)])[(epoch, tag)])


def recheck(
    connection: Connection, user: UUID, link: tuple[UUID, int, str], *, now: datetime, effects: Effects
) -> dict[str, Any]:
    """`POST /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/recheck` (`wg:write`; ADR-1088 section 2 point 4): the link
    goes first in the next assignment of its watching device (`recheck_at`), which gets the hint `pr_watch_now`. The
    hub decides nothing on the client's read; an unknown link `404`."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the watch imports this module

    wg, epoch, tag = link
    rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
    row = connection.execute(watch.link_sql(auto_fix=True), (wg, epoch, tag)).fetchone()
    if row is None:
        raise HubError("not_found")
    connection.execute(
        "UPDATE hub.pr_link_watch SET recheck_at = %s WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (now, wg, epoch, tag),
    )
    if row[4] is not None:
        effects.hint(row[4], HINT, {})
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT_RECHECK,
            result="ok",
            org_id=row[5],
            wg_id=wg,
            task_id=row[0],
            target_kind="pr_link",
            target_id=tag,
            detail={"epoch": epoch},
        ),
    )
    return {"recheck_at": format_time(now)}


def push_devices(connection: Connection, *, now: datetime, online_seconds: int) -> list[UUID]:
    """The online devices to hint `pr_watch_now` after a stored `push` delivery (ADR-1088 section 2 point 3): those
    that have a link with auto-fix in effect assigned, at most once every `HINT_GAP_S` each (`hub.pr_link_watch_hint`,
    updated for those returned)."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the watch imports this module
    from agent_hub.scheduler import load  # noqa: PLC0415 - as the watch

    online = load.online_after(now, online_seconds)
    rows = connection.execute(watch.hinted_devices_sql(), (online, now - timedelta(seconds=HINT_GAP_S))).fetchall()
    devices = sorted({cast(UUID, row[0]) for row in rows}, key=str)
    for device in devices:
        connection.execute(
            "INSERT INTO hub.pr_link_watch_hint (device_id, hinted_at) VALUES (%s, %s) ON CONFLICT (device_id)"
            " DO UPDATE SET hinted_at = EXCLUDED.hinted_at",
            (device, now),
        )
    return devices


def sweep(
    connection: Connection, *, switches: Switches, now: datetime, online_seconds: int, effects: Effects
) -> list[str]:
    """One pass of the job `autofix.sweep` (ADR-1088 section 11): the blocked rows no person was told of yet are told,
    and the tasks whose newest main session ended while their order waits are woken - those a report did not reach
    (an ended session on a device that is away). The rows are taken `FOR UPDATE SKIP LOCKED` after the audit lock (the
    order of `contexts.watch._lock`); a row another writer holds waits for the next pass. The events audited."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the watch imports this module
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415 - the tasks area imports this one

    found = connection.execute(
        "SELECT f.id, f.wg_id, f.epoch, f.tag, f.task_id, f.state FROM hub.pr_link_fix f"
        " WHERE f.state = 'ordered' OR (f.state = 'blocked' AND f.notified_at IS NULL) ORDER BY f.ordered_at, f.id"
        " LIMIT 200"
    ).fetchall()
    tasks = sorted({cast(UUID, row[4]) for row in found if row[5] == ORDERED}, key=str)
    for task_id in tasks:
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(task_id)))
    lock_audit(connection)
    events: list[str] = []
    for row in found:
        held = connection.execute(
            f"SELECT {_ORDER_COLUMNS} FROM hub.pr_link_fix WHERE id = %s FOR UPDATE SKIP LOCKED", (row[0],)
        ).fetchone()
        key: Key = (str(row[1]), row[2], row[3])
        link = links(connection, [key]).get(key)
        if held is None or link is None:  # pragma: no cover - another writer holds it, or the link went
            continue
        order = Order(*held)
        decision = Decision(connection, link, ("hub", None, None), now, switches, effects, events)
        if order.state == BLOCKED and order.notified_at is None:
            _notify(decision, order)
            continue
        if order.state != ORDERED or not link.effective:
            continue
        # an order names a task whose session reported its conflict: the task has a main session
        newest = cast(
            tuple[Any, ...], connection.execute(watch.NEWEST_MAIN.format(task="%s"), (order.task_id,)).fetchone()
        )
        reporter = Reporter(UUID(int=0), newest[0], newest[1], order.task_id, True)
        wake(decision, reporter, online_seconds=online_seconds)
    return events
