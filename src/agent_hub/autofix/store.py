"""The hub's orders to fix a merge conflict of a pull request as priority 1 (ADR-1088 sections 3, 4, 7, 8 and 10;
feature `auto_fix_conflicts`).

The source is the hub's central pull request state, read only through the port `agent_hub.autofix.pulls` (I-5); no
device reads GitHub for this decision. Per pull request, in one transaction (`decide`):

- **Lock**: the pull request's row of `hub.pr_fix_state` is taken `FOR UPDATE SKIP LOCKED`; a decision that does not get
  it ends at once (the holder decides), so no decider ever waits for another.
- **Scope**: a pull request is decided only while its repository is `live`; a repository whose reconciliation stopped
  changes nothing (I-7). An ended pull request (`merged`, `closed`) outdates its open orders. A row that is not
  consistent (I-2: `unknown`, or a `base_sha` that is not the base branch's tip) changes nothing at all.
- **In effect**: the setting is `on` (`hub.pr_fix_setting`, no row: `on`) and the pull request has a task link of the
  central state (I-3, ADR-1137's `core_pull_task`); else an order not handed yet is outdated and nothing else happens -
  a pull request no task is linked to is never ordered and never reported.
- **The responsible task** (`responsible`, the owner's rule): the task of the newest link in role `created` if it is
  open; else the task of the newest link in role `pushed`, `rebased` or `resolved_conflicts` (the one that pushed
  last) if it is open; else none.
- **Clean** sets `cleared_at` on every order and outdates an open one. **Conflict**:
  - an open order of a task that is no longer the responsible one (closed, or another task took over) ends -
    `superseded` by the responsible task's new order, else `outdated` - and is cleared, so it neither blocks that order
    nor holds its key;
  - no responsible task: `blocked/no_task`, bound to the task of the newest `created` link (the pull request's owner,
    also when closed), else of the newest `pushed`, `rebased` or `resolved_conflicts` link; with neither, bound to no
    task: audited once per pull request and head, and nobody is told;
  - a fork whose owner has not installed the platform's App (`pulls.APP_SLUG`, I-6): `blocked/fork_unwritable` before
    any order, with the install link as its step (`blocked.step`);
  - while the hub leads the pull requests of a workgroup (`agent_hub.coordinator.hubleads`), one whose conflict its
    coordinator orders for a task of it, the responsible one or, once that one is closed or out of the mode, another
    task in the mode: no order here and no `no_task`, since the coordinator orders the base merge at once (`_led`); one
    the coordinator drives but gives no conflict job (a head without a change, or a question to the person that a
    conflict does not end) is ordered here as before; a conflict the coordinator ordered on this very head while the
    hub led gets no order here either once the setting is off, and every new one is ordered here; once the task is out
    of the mode or closed, such a job counts only while its session may still work on it (`still_fixing`);
  - a head the session's own operation found unwritable (`OPERATION_CODES`, read by the sweep, `blocked.refusals`) or
    whose wake failed (`wake_failed`, `wake.wake`): no new order for that head (`HEAD_BLOCKED`);
  - a conflict a session of the responsible task was told of already, by the conflict watch of its device (ADR-608) or
    by the guard of open pull requests (ADR-1517) (`_told_otherwise`): no order, and one no device got yet ends
    `outdated`, so a notice and an order never both reach a session for one conflict;
  - else an order (`hub.pr_fix`, `ordered`, priority 1, the text the hub builds with `autofix.instruction`), one per
    conflict: a conflict is the pull request on one head until a clean read, whatever the tip of its base. So there is
    none while one of the same pull request and head exists that no clean read cleared; a push to the base makes no new
    order, and neither ends nor renews the open one, whose session merges the newest base anyway. Of a conflict that
    came back on the same head a new order waits until the newest one a session took was ordered at least `SAME_HEAD_S`
    ago, its turn ended and the task waits for no person's answer (decision 4). An open order of another head is
    `superseded` by the new one, else `outdated`: a pull request never has two open orders. `pr_fix_once`
    holds one order of a pull request, head and base against a concurrent decision. A conflict that stays
    although its order was taken is told again by the guard of open pull requests alone (ADR-1517 section 14), never by
    a second order.
- A blocked occasion is told once per pull request, head and reason (`pr.conflict_unfixable`, `notify`) to the task's
  assignee, else its owner.

Everything is audited `pr.auto_fix {pull_id, event, order_id, reason, code}` on the order's task and counted as
`agent_auto_fix_total{event}` after the commit (`count`). The hub deletes nothing (E-66).
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import chain
from agent_hub.audit.chain import AuditRow, append_audit, append_audits
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import busy
from agent_hub.features import AUTO_FIX_CONFLICTS, Switches
from agent_hub.notifications import work as notices
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.prompts import PLATFORM_TURN
from agent_hub.sessions.taskstate import TaskRow

from . import instruction
from . import pulls as port

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.autofix")
FEATURE = AUTO_FIX_CONFLICTS
AUDIT = "pr.auto_fix"
AUDIT_SETTING = "pr.auto_fix_setting"
NOTIFICATION = "pr.conflict_unfixable"
HINT = "fix_order_now"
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
"""The states of a row of `hub.pr_fix` (`contracts/enums/auto-fix-states.json`)."""
OPEN = (ORDERED, HANDED)
SHOWN = (ORDERED, HANDED, TAKEN, BLOCKED)
IDLE = "idle"
NO_TASK, WAKE_FAILED, UNDELIVERED, FORK_UNWRITABLE = "no_task", "wake_failed", "undelivered", "fork_unwritable"
OPERATION_CODES = ("branch_protected", "repo_not_allowed", "identity", "not_connected", "merge_unsupported")
"""The refusals of the session's own `github.merge_base` or `github.push` that block a head (section 8)."""
FORK_CODES = ("repo_read_only", "repo_not_accessible")
"""The refusals of the session's own operation for a branch the platform cannot write (a fork without the App): they
block the head as `fork_unwritable` (section 8)."""
HEAD_BLOCKED = (*OPERATION_CODES, WAKE_FAILED, FORK_UNWRITABLE)
"""The blocked reasons after which no new order is made for that head (a new head is ordered again; sections 6a, 8)."""
PUSHED_ROLES = ("pushed", "rebased", "resolved_conflicts")
"""The roles of a task link by which a task pushed to the pull request's branch (`responsible`)."""
REASONS = (FORK_UNWRITABLE, *OPERATION_CODES, NO_TASK, WAKE_FAILED, UNDELIVERED)
"""`contracts/enums/auto-fix-reasons.json`."""
EVENTS = (ORDERED, HANDED, TAKEN, OUTDATED, SUPERSEDED, LOST, BLOCKED, "started", "notified")
ENDED = frozenset({OUTDATED, SUPERSEDED, LOST, BLOCKED})
"""The events after which an order may no longer stand (`repairing`)."""
FIX_ENDED_SIGNAL = "pull.fix_ended"
"""The signal after the commit of such an event, or of a clean read that cleared an order (`pull_id`): a merge request
may wait for it (`agent_hub.merging.signals`)."""
PRIORITY = 1
SAME_HEAD_S = 3600
"""For a conflict that came back on the same head, a new order only when the newest order a session took was ordered at
least this long ago (decision 4); and how long a notice of the guard of open pull requests stands for an
order (`_told_otherwise`)."""
REHAND_AFTER_S = 300
"""`rehand_after_s` of an order: a device hands a handed order again when its prompt was not taken this long after the
hand-over (the order's prompt ID makes it the same prompt; ADR-1088 section 13)."""
HOLD_S = 900
"""`hold_s` of an order: the longest a device holds a person's prompt back behind a handed priority-1 prompt that was
not taken yet; then the person's prompt is delivered all the same (ADR-1088 section 13)."""
TURN_ENDED = ("idle", "suspended", "failed", "stopped")
"""Session states that end the turn that took an order (`hub.session_transition`)."""
TURN_SKEW_S = 60
"""How long before `handed_at` a turn begun with a platform prompt still counts as the order's turn (`turn_end`): the
device hands the prompt before it reports `handed`, an idle session's guest may accept it before that report arrives,
and the transition carries the device's time."""
WAITING_PERSON = (
    "(SELECT 1 FROM hub.task_attention a WHERE a.task_id = %s AND a.category = 'needs_decision'"
    " AND a.reason IN ('question', 'approval'))"
)
"""The task waits for a person's answer: its attention record names an open `human.question` or `human.approval`."""
PULL_LOCK = 742181088
"""The advisory lock class of one pull request's auto-fix rows, with `hashtext(pull_id)` (`hold`)."""
LOCK_WAIT_MS = 50
"""The longest a person's or a device's request waits for the pull request's lock and decision row (`hold`), well
inside the maximum of ADR-1191: every other holder is one short transaction - one decision, one pull request of the
sweep (`jobs.sweep`) or another such request."""
METRIC = "agent_auto_fix_total"
COUNTS: Counter[str] = Counter()
_lock = threading.Lock()


def enabled(switches: Switches | None) -> bool:
    """Whether the feature is on for the hub of `switches` (None: a caller without switches, off)."""
    return switches is not None and switches.enabled(FEATURE)


def count(event: str) -> None:
    """Count one event of `agent_auto_fix_total` after the commit (the log line and the process counter)."""
    with _lock:
        COUNTS[event] += 1
    LOG.info("metric %s event=%s", METRIC, event)


@dataclass(frozen=True)
class Order:
    """A row of `hub.pr_fix`."""

    id: UUID
    pull_id: UUID
    org_id: UUID
    task_id: UUID | None
    """None only for a `no_task` row of a pull request whose links name no owner and no pusher the hub knows."""
    head_sha: str
    base_sha: str
    base_ref: str
    state: str
    reason: str | None
    text: str | None
    session_id: UUID | None
    started_session_id: UUID | None
    error_code: str | None
    ordered_at: datetime
    handed_at: datetime | None
    taken_at: datetime | None
    ended_at: datetime | None
    cleared_at: datetime | None
    notified_at: datetime | None

    @property
    def task(self) -> UUID:
        """The order's task: every row but a `no_task` one without a task (`task_id`) has one."""
        return cast(UUID, self.task_id)


COLUMNS = (
    "id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, reason, text, session_id, started_session_id,"
    " error_code, ordered_at, handed_at, taken_at, ended_at, cleared_at, notified_at"
)


def orders(
    connection: Connection, pull_id: UUID, *, lock: bool = False, only: tuple[str, ...] | None = None
) -> list[Order]:
    """The rows of the pull request, newest first; `only` the rows in these states."""
    rows = connection.execute(
        f"SELECT {COLUMNS} FROM hub.pr_fix WHERE pull_id = %s{'' if only is None else ' AND state = ANY(%s)'}"
        f" ORDER BY ordered_at DESC, id DESC{' FOR UPDATE' if lock else ''}",
        (pull_id,) if only is None else (pull_id, list(only)),
    ).fetchall()
    return [Order(*row) for row in rows]


def order_of(connection: Connection, order_id: UUID, *, lock: bool = False) -> Order | None:
    row = connection.execute(
        f"SELECT {COLUMNS} FROM hub.pr_fix WHERE id = %s{' FOR UPDATE' if lock else ''}", (order_id,)
    ).fetchone()
    return None if row is None else Order(*row)


def setting(connection: Connection, pull_id: UUID) -> str:
    row = connection.execute("SELECT setting FROM hub.pr_fix_setting WHERE pull_id = %s", (pull_id,)).fetchone()
    return ON if row is None else cast(str, row[0])


def in_effect(connection: Connection, switches: Switches | None, pull_id: UUID) -> bool:
    """Whether auto-fix of the pull request is still in effect for a new hand-over or wake: the feature is on and the
    setting is `on` (section 7: `off` takes effect at once, a handed order only runs to its end)."""
    return enabled(switches) and setting(connection, pull_id) == ON


@dataclass
class Decision:
    """One transaction's decisions: who acts, the time, the switches, the effects and the events audited."""

    connection: Connection
    now: datetime
    switches: Switches
    effects: Effects
    actor: tuple[str, UUID | None, UUID | None] = ("hub", None, None)
    events: list[str] = field(default_factory=list)
    held: list[AuditRow] | None = None
    """None: every row is appended at once; a list: the rows wait there until `flush`, so a request or a step of the
    sweep takes the audit lock (`append_audits`) last and once, held only until its commit (ADR-1191)."""
    try_lock: bool = False
    """`flush` tries the audit lock (`audit.chain.try_audit_lock`, the sweep) instead of waiting for it (a request)."""

    def audit(self, order: Order, event: str, code: str | None = None) -> None:
        """`pr.auto_fix` on the order's task (actor `(kind, id, device)`; target the pull request)."""
        kind, actor_id, device = self.actor
        wg = self.connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (order.task_id,)).fetchone()
        self.append(
            AuditRow(
                at=self.now,
                actor_kind=kind,
                actor_id=actor_id,
                action=AUDIT,
                result="ok",
                org_id=order.org_id,
                wg_id=None if wg is None else cast(UUID, wg[0]),
                task_id=order.task_id,
                session_id=order.session_id,
                device_id=device,
                target_kind="pull",
                target_id=str(order.pull_id),
                detail={
                    "pull_id": str(order.pull_id),
                    "event": event,
                    "order_id": str(order.id),
                    "reason": order.reason if event in (BLOCKED, "notified", LOST) else None,
                    "code": code,
                },
            ),
        )
        self.events.append(event)
        if event in ENDED:
            self.effects.signal(FIX_ENDED_SIGNAL, pull_id=order.pull_id)

    def append(self, row: AuditRow) -> None:
        """Append `row` to the audit chain now, or hold it for `flush` (`held`)."""
        if self.held is None:
            append_audit(self.connection, row)
        else:
            self.held.append(row)

    def flush(self) -> None:
        """Append the held rows in their order with one take of the audit lock (`append_audits`; tried first with
        `try_lock`, `AuditHeld` when another transaction holds it)."""
        if self.held:
            if self.try_lock:
                chain.try_audit_lock(self.connection)
            append_audits(self.connection, self.held)
            self.held = []


def set_row(connection: Connection, order: Order, **values: Any) -> Order:
    """Update the row (`values` by column) and return it as stored."""
    names = ", ".join(f"{name} = %s" for name in values)
    row = connection.execute(
        f"UPDATE hub.pr_fix SET {names} WHERE id = %s RETURNING {COLUMNS}", (*values.values(), order.id)
    ).fetchone()
    return Order(*cast(tuple[Any, ...], row))


def _insert(connection: Connection, pull: port.Pull, values: dict[str, Any], now: datetime) -> Order | None:
    """A new row; None when `pr_fix_once` holds one of the same pull request, head and base already (a concurrent
    decision made it)."""
    order_id = UUID(uuid7(int(now.timestamp() * 1000)))
    text = values.get("text")
    if callable(text):
        text = text(order_id)
    row = connection.execute(
        "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, reason, text,"
        " ordered_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"
        f" RETURNING {COLUMNS}",
        (
            order_id,
            pull.id,
            pull.org_id,
            values["task_id"],
            pull.head_sha,
            pull.base_sha,
            pull.base_ref,
            values["state"],
            values.get("reason"),
            text,
            now,
        ),
    ).fetchone()
    return None if row is None else Order(*row)


def end(decision: Decision, found: Iterable[Order], states: tuple[str, ...], into: str, *, clear: bool = False) -> None:
    """End the orders in `states` as `into` (`outdated`, `superseded`), audited. An order that ends before it was handed
    (`ordered`) was never sent: it is cleared too (`cleared_at`), so it does not use up the one order per conflict
    (`_may_order`, `pr_fix_once`) - after `off` and `on` again, or a task link that came back, the
    conflict that is still open is ordered again. `clear` clears every order it ends (one whose task is no longer the
    responsible one, `_conflict`). Any other order keeps the `cleared_at` stored: `found` may have been read before a
    clean read cleared it in the same transaction (`decide`), so it is never written back."""
    now = decision.now
    for order in found:
        if order.state in states:
            values: dict[str, Any] = {"state": into, "ended_at": now}
            if clear or order.state == ORDERED:
                values["cleared_at"] = order.cleared_at or now
            row = set_row(decision.connection, order, **values)
            decision.audit(row, into)


def notify(decision: Decision, order: Order) -> None:
    """Tell a person of a blocked or undelivered occasion once per pull request, head and reason
    (`pr.conflict_unfixable`): the task's assignee, else its owner; `notified_at` is set also when that person reads
    the workgroup no more or switched the kind off, so nothing is told in a loop. `notified` is audited only when a
    person was told."""
    connection, now = decision.connection, decision.now
    told = connection.execute(
        "SELECT 1 FROM hub.pr_fix WHERE pull_id = %s AND reason = %s AND head_sha = %s AND notified_at IS NOT NULL"
        " AND id <> %s",
        (order.pull_id, order.reason, order.head_sha, order.id),
    ).fetchone()
    stored = set_row(connection, order, notified_at=now)
    if told is not None:
        return
    row = cast(
        tuple[Any, ...],
        connection.execute(
            "SELECT id, org_id, wg_id, owner_id, state, state_reason, assignee_id FROM hub.task WHERE id = %s",
            (order.task,),
        ).fetchone(),
    )
    task = TaskRow(*row[:6])
    recipient = cast(UUID, row[6] or task.owner_id)
    ref = f"{order.reason}:{order.id}:{order.pull_id}"
    if notices.notify(connection, decision.switches, NOTIFICATION, task, [recipient], actor=None, now=now, ref=ref):
        notices.announce(decision.effects, task.id, now)
        decision.audit(stored, "notified")


def block(decision: Decision, pull: port.Pull, task_id: UUID | None, reason: str) -> None:
    """A conflict the hub cannot order: one blocked row per pull request, head and reason, told once - a `no_task` row
    without a task (`responsible`) is audited and told to nobody."""
    found = decision.connection.execute(
        "SELECT 1 FROM hub.pr_fix WHERE pull_id = %s AND state = 'blocked' AND reason = %s AND head_sha = %s",
        (pull.id, reason, pull.head_sha),
    ).fetchone()
    if found is not None:
        return
    row = cast(
        Order,
        _insert(decision.connection, pull, {"task_id": task_id, "state": BLOCKED, "reason": reason}, decision.now),
    )
    decision.audit(row, BLOCKED)
    if row.task_id is not None:
        notify(decision, row)


def responsible(connection: Connection, tasks: Sequence[port.PullTask]) -> tuple[UUID | None, UUID | None]:
    """The responsible task of a pull request over its task links (module docstring, the owner's rule) and the task a
    `no_task` report is bound to: the newest `created` link's task if open, else the task of the newest `PUSHED_ROLES`
    link if open; else `(None, report)` with `report` the task of the newest `created` link (the pull request's owner,
    also when closed), else of the newest `PUSHED_ROLES` link, else None. A task the hub does not hold counts as neither
    (`(None, None)` without a link)."""
    rows = connection.execute(
        "SELECT id, state FROM hub.task WHERE id = ANY(%s)", ([link.task_id for link in tasks],)
    ).fetchall()
    known = {cast(UUID, row[0]): cast(str, row[1]) for row in rows}
    newest_first = sorted((link for link in tasks if link.task_id in known), key=lambda link: link.at, reverse=True)
    found = [
        next((link for link in newest_first if link.role in roles), None) for roles in (("created",), PUSHED_ROLES)
    ]
    for newest in found:
        if newest is not None and known[newest.task_id] != "closed":
            return newest.task_id, newest.task_id
    report = next((link.task_id for link in found if link is not None), None)
    return None, report


_TURN_ENDS = (
    "FROM hub.session_transition e WHERE e.session_id = {session} AND e.state = ANY(%(ended)s) AND e.seq >"
    " (SELECT min(w.seq) FROM hub.session_transition w WHERE w.session_id = {session} AND w.state = 'working'"
    " AND w.reason = %(reason)s AND w.at >= {handed} - make_interval(secs => %(skew)s))"
)
"""The transitions that end the turn of the order whose session is `{session}` and whose hand-over is `{handed}`
(`turn_end`), with the parameters `ended`, `reason` and `skew` (`_TURN_PARAMETERS`): one text for the read of one order
and for `fixing`, which reads it for every order of a pr-watch read in its own statement."""
_TURN_PARAMETERS = {"ended": list(TURN_ENDED), "reason": PLATFORM_TURN, "skew": TURN_SKEW_S}
_TURN_END = "SELECT min(e.at) " + _TURN_ENDS.format(session="%(session)s", handed="%(handed)s")


def turn_end(connection: Connection, order: Order) -> datetime | None:
    """The end of the order's turn (ADR-1088 section 8): the first transition of the order's session that ends a turn
    after that session began a turn with a platform prompt (`working` with reason `prompts.PLATFORM_TURN`) at
    `handed_at` or at most `TURN_SKEW_S` before it. None while that turn runs or has not begun. A turn the hand-over
    interrupted (the session was working when the order was handed) ends before the order's turn begins and is not its
    end; the hub never waits for the device's `taken` report, which comes up to a fetch later."""
    row = connection.execute(
        _TURN_END, {**_TURN_PARAMETERS, "session": order.session_id, "handed": order.handed_at}
    ).fetchone()
    return cast(datetime | None, cast(tuple[Any, ...], row)[0])


def _turn_ended(connection: Connection, order: Order) -> bool:
    return turn_end(connection, order) is not None


def _may_order(decision: Decision, found: list[Order], pull: port.Pull, task_id: UUID, stale: set[UUID]) -> bool:
    """No repeats (module docstring; decision 4); `stale` are the orders this decision ends anyway. An order of the head
    that no clean read and no change of the responsible task cleared is this conflict's one order, in whatever state it
    is and whatever its base was: an open one, a taken one, and one a device refused or that ended after its hand-over.
    One ended before it was handed was never sent and is cleared (`end`). After a clean read the conflict is a new one,
    and the hour of its head counts from the newest order of that head a session took."""
    made = [order for order in found if order.state != BLOCKED and order.id not in stale]
    same = [order for order in made if order.head_sha == pull.head_sha]
    if any(order.cleared_at is None or order.state in OPEN for order in same):
        return False
    taken = next((order for order in same if order.taken_at is not None), None)
    if taken is None:
        return True
    connection = decision.connection
    if taken.ordered_at > decision.now - timedelta(seconds=SAME_HEAD_S) or not _turn_ended(connection, taken):
        return False
    return connection.execute(f"SELECT EXISTS {WAITING_PERSON}", (task_id,)).fetchone() == (False,)


_TOLD_OTHERWISE = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull p JOIN hub.pr_link_watch w ON w.repo_id = p.repo_id"
    " AND w.number = p.number JOIN hub.session s ON s.id = w.told_session_id WHERE p.id = %(pull)s"
    " AND w.repo_id IS NOT NULL AND w.state = 'conflict' AND w.told_key = w.conflict_key AND s.task_id = %(task)s"
    " AND COALESCE(w.told_head, p.head_sha) = p.head_sha)"
    " OR EXISTS (SELECT 1 FROM hub.core_pull p JOIN hub.core_pull_order o ON o.repo_id = p.repo_id"
    " AND o.number = p.number AND o.head_sha = %(head)s WHERE p.id = %(pull)s AND o.task_id = %(task)s"
    " AND o.kind IN ('notice', 'start') AND o.next_step = 'conflict' AND o.ordered_at > %(since)s"
    " AND (o.retired_at IS NULL OR o.delivered_at IS NOT NULL))"
)
"""A session of the task was told of the pull request's conflict by the conflict watch of its device, whose report the
watch row keeps with the head it was told of (`agent_hub.contexts.watch`, "Once per conflict"; a prompt of an earlier
head tells nothing of this one, `watch.TOLD_HEAD`), or the guard of open pull requests named the conflict
as the next step of this head since `since` (`agent_hub.openpulls.store`; a notice retired before a device took it told
nobody). By the primary key of `hub.core_pull` and the indexes `pr_link_watch_pull` and `core_pull_order_head`."""


def _told_otherwise(decision: Decision, pull: port.Pull, task_id: UUID) -> bool:
    """Whether the responsible task knows the conflict already by another way than an order (`_TOLD_OTHERWISE`). The
    guard's notice counts for `SAME_HEAD_S`, so a conflict that came back after a clean read is ordered again."""
    since = decision.now - timedelta(seconds=SAME_HEAD_S)
    named = {"pull": pull.id, "task": task_id, "head": pull.head_sha, "since": since}
    return bool(cast(tuple[bool], decision.connection.execute(_TOLD_OTHERWISE, named).fetchone())[0])


def newest_session(connection: Connection, task_id: UUID) -> tuple[UUID, str, UUID | None] | None:
    """`(id, state, device_id)` of the task's newest main session."""
    row = connection.execute(
        "SELECT id, state, device_id FROM hub.session WHERE task_id = %s AND depth = 0"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return None if row is None else (cast(UUID, row[0]), cast(str, row[1]), cast(UUID | None, row[2]))


def hint(decision: Decision, task_id: UUID) -> None:
    """The content-free hint `fix_order_now` to the device of the task's newest main session (after the commit)."""
    found = newest_session(decision.connection, task_id)
    if found is not None and found[2] is not None:
        decision.effects.hint(found[2], HINT, {})


def _text(pull: port.Pull) -> Any:
    """The builder of the order's instruction text (section 5): v2 with its reason line (`instruction.ordered`, the
    hub's copy of the text, ADR-1088 section 9), from the central state."""

    def build(order_id: UUID) -> str:
        return instruction.ordered(
            pull.repo,
            pull.number,
            base_ref=pull.base_ref,
            base_sha=pull.base_sha,
            head_sha=pull.head_sha,
            order_id=str(order_id),
        )

    return build


def hold(connection: Connection, pull_id: UUID, org_id: UUID, *, wait: bool = False) -> bool:
    """Take the pull request's row of `hub.pr_fix_state` (created first when missing): every writer of `hub.pr_fix`
    takes it before any order row, so the order rows of a pull request have one writer at a time. The decider and the
    sweep never wait (`SKIP LOCKED`: False when another transaction holds it, which then decides); a person's or a
    device's request waits (`wait`), at most `LOCK_WAIT_MS` for the advisory lock and the row together (`lock_timeout`
    of these two statements; ADR-1191 section 7), and is refused after that with the hub's refusal of a held lock
    (`agent_hub.errors.busy`: `503 unavailable`, `Retry-After: 1`). The pull request's advisory lock
    (`PULL_LOCK`) comes first, tried unless `wait`: so no decider waits either for another transaction's row of a pull
    request it sees for the first time, which that transaction has inserted and not committed yet. A row created here,
    before any decision, carries version 0 and the epoch as `decided_at` (never decided), so a pull request that was
    only held stays first in the sweep's order."""
    if not wait:
        tried = connection.execute(
            "SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (PULL_LOCK, str(pull_id))
        ).fetchone()
        if not cast(tuple[bool], tried)[0]:
            return False
        return _row(connection, pull_id, org_id, wait=False)
    # the bound is set in the statement that reads the setting before it (the subquery is evaluated first), and the
    # advisory lock is taken in the statement that creates the decision row when it is missing
    before = cast(
        tuple[str],
        connection.execute(
            "SELECT b.before, pg_catalog.set_config('lock_timeout', %s, true) FROM"
            " (SELECT pg_catalog.current_setting('lock_timeout') AS before OFFSET 0) b",
            (f"{LOCK_WAIT_MS}ms",),
        ).fetchone(),
    )[0]
    try:
        held = _row(connection, pull_id, org_id, wait=True)
    except psycopg.errors.LockNotAvailable:
        raise busy() from None  # the transaction is rolled back: nothing of the request is kept
    connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", (before,))
    return held


_REPAIRING = (
    "SELECT EXISTS (SELECT 1 FROM hub.pr_fix WHERE pull_id = %s AND head_sha = %s AND state = ANY(%s)"
    " AND cleared_at IS NULL)"
)
"""An order of the pull request's head stands: ordered, handed or taken, and no clean read cleared it (`repairing`)."""


def repairing(connection: Connection, pull_id: UUID, head: str, *, conflict: bool) -> bool:
    """Whether an order of auto-fix for the head stands, which the coordinator that leads the pull request waits for
    instead of ordering the same conflict again (`agent_hub.coordinator.machine.Facts.fix_open`). For a `conflict` the
    pull request's advisory lock (`PULL_LOCK`) is tried first and kept until the coordinator's decision is committed: so
    auto-fix, which reads that decision under the same lock (`hold`, `_led`), never orders beside it; a lock another
    transaction holds counts as an order that stands, and the next pass reads again."""
    if conflict:
        tried = connection.execute(
            "SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (PULL_LOCK, str(pull_id))
        ).fetchone()
        if not cast(tuple[bool], tried)[0]:
            return True
    # a statement of its own after the lock, so it reads what the holder before committed
    row = connection.execute(_REPAIRING, (pull_id, head, [*OPEN, TAKEN])).fetchone()
    return bool(cast(tuple[bool], row)[0])


def _row(connection: Connection, pull_id: UUID, org_id: UUID, *, wait: bool) -> bool:
    """Create the decision row when missing and take it; with `wait`, the pull request's advisory lock is taken first,
    in the same statement (the subquery is evaluated before the row is inserted)."""
    if wait:
        connection.execute(
            "INSERT INTO hub.pr_fix_state (pull_id, org_id, version, decided_at) SELECT %s, %s, 0, 'epoch'"
            " FROM (SELECT pg_advisory_xact_lock(%s, hashtext(%s)) OFFSET 0) l ON CONFLICT (pull_id) DO NOTHING",
            (pull_id, org_id, PULL_LOCK, str(pull_id)),
        )
    else:
        connection.execute(
            "INSERT INTO hub.pr_fix_state (pull_id, org_id, version, decided_at) VALUES (%s, %s, 0, 'epoch')"
            " ON CONFLICT (pull_id) DO NOTHING",
            (pull_id, org_id),
        )
    row = connection.execute(
        f"SELECT 1 FROM hub.pr_fix_state WHERE pull_id = %s FOR UPDATE{'' if wait else ' SKIP LOCKED'}", (pull_id,)
    ).fetchone()
    return row is not None


def decide(
    decision: Decision, pull: port.Pull, tasks: Sequence[port.PullTask], *, installed: bool | None = None
) -> None:
    """Decide auto-fix of one pull request of the central state (module docstring). `tasks` are its task links (I-3);
    `installed` whether the platform's App is installed on the head's owner (I-6, None: not known)."""
    connection, now = decision.connection, decision.now
    if not hold(connection, pull.id, pull.org_id):
        return
    # the time of this decision moves the pull request to the end of the sweep's order, also when nothing changes
    connection.execute(
        "UPDATE hub.pr_fix_state SET version = GREATEST(version, %s), decided_at = %s WHERE pull_id = %s",
        (pull.version, now, pull.id),
    )
    if not pull.live:  # a repository whose reconciliation stopped changes nothing (I-7)
        return
    found = orders(connection, pull.id, lock=True)
    if pull.state != "open":
        end(decision, found, OPEN, OUTDATED)
        return
    if not pull.consistent:
        return
    if setting(connection, pull.id) == OFF or not tasks:
        end(decision, found, (ORDERED,), OUTDATED)
        return
    if pull.mergeable == "clean":
        cleared = connection.execute(
            "UPDATE hub.pr_fix SET cleared_at = %s WHERE pull_id = %s AND cleared_at IS NULL", (now, pull.id)
        )
        if cleared.rowcount > 0:  # also a taken order, which ends by this alone (`repairing`)
            decision.effects.signal(FIX_ENDED_SIGNAL, pull_id=pull.id)
        end(decision, found, OPEN, OUTDATED)
        return
    _conflict(decision, pull, tasks, found, installed)


def _led(decision: Decision, pull: port.Pull) -> bool:
    """The hub's coordinator drives the pull request - for its responsible task, or for another open task in the mode
    once that one is out of it - and orders the conflict at once, while the hub leads the pull requests of the driving
    task's workgroup (`agent_hub.coordinator.hubleads`), or it ordered the conflict of this very head while the hub led,
    whatever the setting says since - read in the one statement of `agent_hub.coordinator.store.leading`. Or a session
    may still work on the job it got on this head before its task left the mode or was closed (`still_fixing`)."""
    from agent_hub.coordinator import store as coordinator  # noqa: PLC0415 - the coordinator reads this module

    connection = decision.connection
    return coordinator.leading(connection, pull.id) or coordinator.still_fixing(connection, pull.id, decision.now)


def _conflict(
    decision: Decision, pull: port.Pull, tasks: Sequence[port.PullTask], found: list[Order], installed: bool | None
) -> None:
    """A consistent conflict of a pull request in effect (module docstring, "Conflict")."""
    connection, now = decision.connection, decision.now
    # an order of another head is stale whether handed or not (a pull request has one open order); one of another base
    # of the same head is not: it is the same conflict, and its session merges the newest base anyway
    stale = {o.id for o in found if o.state in OPEN and o.head_sha != pull.head_sha}
    task_id, report = responsible(connection, tasks)
    # an open order of a task that is no longer the responsible one (closed, or another task took over) ends and is
    # cleared: its task no longer fetches it, and it must neither block the responsible task's order nor hold its key
    moved = {o.id for o in found if o.state in OPEN and o.task_id != task_id and o.id not in stale}
    reason = NO_TASK if task_id is None else FORK_UNWRITABLE if pull.head_is_fork and installed is False else None
    if reason != FORK_UNWRITABLE and _led(decision, pull):
        # the coordinator orders the base merge itself (ADR-1417 addendum of 2026-12-24): never a second order here
        end(decision, found, (ORDERED,), OUTDATED)
        if task_id is None:  # an order handed to a closed task: nobody works on it, so the coordinator waits for none
            end(decision, [o for o in found if o.id in moved], OPEN, OUTDATED, clear=True)
        return
    if reason is not None:
        end(decision, [o for o in found if o.id in stale], OPEN, OUTDATED)
        end(decision, [o for o in found if o.id in moved], OPEN, OUTDATED, clear=True)
        block(decision, pull, task_id or report, reason)
        return
    refused = any(o.state == BLOCKED and o.reason in HEAD_BLOCKED and o.head_sha == pull.head_sha for o in found)
    told = _told_otherwise(decision, pull, cast(UUID, task_id))
    if told:  # the session knows this conflict: an order no device got yet is not handed beside it
        end(decision, [o for o in found if o.id not in stale | moved], (ORDERED,), OUTDATED)
    may = not (refused or told) and _may_order(decision, found, pull, cast(UUID, task_id), stale | moved)
    into = SUPERSEDED if may else OUTDATED
    end(decision, [o for o in found if o.id in moved], OPEN, into, clear=True)  # cleared before `pr_fix_once`
    order = None
    if may:
        order = _insert(connection, pull, {"task_id": task_id, "state": ORDERED, "text": _text(pull)}, now)
    end(decision, [o for o in found if o.id in stale], OPEN, SUPERSEDED if order is not None else OUTDATED)
    if order is not None:
        decision.audit(order, ORDERED)
        hint(decision, cast(UUID, task_id))


# ------------------------------------------------------------------------------------------------------------ reads


def _state_of(order: Order | None) -> str:
    if order is None or order.state not in SHOWN or order.cleared_at is not None:
        return IDLE
    return order.state


def _step(order: Order, pull: port.Pull | None) -> dict[str, Any] | None:
    if order.reason == FORK_UNWRITABLE and pull is not None and pull.head_owner_id is not None:
        url = f"https://github.com/apps/{port.APP_SLUG}/installations/new/permissions?target_id={pull.head_owner_id}"
        return {"reason": order.reason, "url": url}
    return {"reason": cast(str, order.reason), "url": None}


_NEWEST = (
    "SELECT w.id, s.setting, {columns}, l.last FROM unnest(%s::uuid[]) AS w(id)"
    " LEFT JOIN hub.pr_fix_setting s ON s.pull_id = w.id"
    " LEFT JOIN LATERAL (SELECT {columns} FROM hub.pr_fix f WHERE f.pull_id = w.id"
    " ORDER BY f.ordered_at DESC, f.id DESC LIMIT 1) f ON true"
    " LEFT JOIN LATERAL (SELECT max(o.ordered_at) AS last FROM hub.pr_fix o WHERE o.pull_id = w.id"
    " AND o.state <> 'blocked') l ON true"
).format(columns=", ".join("f." + column.strip() for column in COLUMNS.split(",")))
"""Per pull request its setting, newest order and the time of its newest order that is no blocked row, in one
statement (`states`)."""


def states(
    connection: Connection, pull_ids: Iterable[UUID], *, known: dict[UUID, port.Pull] | None = None
) -> dict[UUID, dict[str, Any]]:
    """`auto_fix {setting, effective, state, reason, last_ordered_at, order, step}` per pull request (section 10): for
    the read by repository and number (`by_ref`) and the setting's answer, which passes the pull requests it read
    already (`known`). While the central state is not bound nothing is in effect."""
    wanted = list(dict.fromkeys(pull_ids))
    if not wanted:
        return {}
    state = port.bound()
    if known is None:
        known = {} if state is None else state.pulls(connection, wanted)
    linked = {} if state is None else state.tasks_of(connection, wanted)
    rows = connection.execute(_NEWEST, (wanted,)).fetchall()
    found = {
        cast(UUID, row[0]): (cast(str | None, row[1]), None if row[2] is None else Order(*row[2:21]), row[21])
        for row in rows
    }
    answer: dict[UUID, dict[str, Any]] = {}
    for pull_id in wanted:
        pull = known.get(pull_id)
        stored, order, last = found.get(pull_id, (None, None, None))
        value = stored or ON
        shown = _state_of(order)
        effective = (
            value == ON and pull is not None and pull.state == "open" and pull.live and bool(linked.get(pull_id))
        )
        answer[pull_id] = {
            "setting": value,
            "effective": effective,
            "state": shown,
            "reason": order.reason if shown == BLOCKED and order is not None else None,
            "last_ordered_at": None if last is None else format_time(last),
            "order": (
                None
                if order is None
                else {"id": str(order.id), "state": order.state, "at": format_time(order.ordered_at)}
            ),
            "step": _step(order, pull) if shown == BLOCKED and order is not None else None,
        }
    return answer


def by_ref(connection: Connection, org_id: UUID, refs: Iterable[tuple[str, int]]) -> dict[tuple[str, int], Any]:
    """`auto_fix` per pull request named by repository and number (`owner/name`, lower case, and the number) of the
    organization, None for one the central state does not hold (`GET /v1/orgs/{org}/pulls/auto-fix`, section 13)."""
    wanted = list(dict.fromkeys(refs))
    state = port.bound()
    found = {} if state is None or not wanted else state.find(connection, org_id, wanted)
    shown = states(connection, [pull.id for pull in found.values()], known={pull.id: pull for pull in found.values()})
    return {ref: shown[found[ref].id] if ref in found else None for ref in wanted}


def ref(pull: port.Pull) -> str:
    """`owner/name#n` of a pull request, as the clients name it."""
    return f"{pull.repo}#{pull.number}"


_FIXING = (
    "SELECT f.task_id, f.pull_id FROM hub.pr_fix f WHERE f.task_id = ANY(%(tasks)s::uuid[])"
    " AND f.state IN ('ordered', 'handed', 'taken') AND f.settled_at IS NULL"
    " AND (f.state IN ('ordered', 'handed') OR NOT EXISTS (SELECT 1 "
    + _TURN_ENDS.format(session="f.session_id", handed="f.handed_at")
    + "))"
)
"""The pull requests of the orders of `tasks` that may still be fixing (`fixing`): open (`OPEN`), or taken while their
turn runs - no transition ended the turn `turn_end` reads, folded in per order (ADR-1191: before, one statement per
taken order and link). It reads only the open and unsettled orders of the index `pr_fix_task_unsettled` (its predicate
in the same words); a taken order the sweep settled (`settled_at`, its turn ended) is never read."""


def fixing(connection: Connection, watched: Mapping[port.Link, UUID]) -> dict[port.Link, list[str]]:
    """`auto_fix.fixing` of ADR-608's assignment per link, `watched` naming each link's watching task as the assignment
    read it (`agent_hub.contexts.watch.WATCHING_TASK`): the pull requests (`owner/name#n`) of the orders of that task
    that are open (`ordered`, `handed`), or taken while their turn runs (section 6). The device hands no conflict notice
    of its own for a link whose pull request it opened is one of them, and reports that link told by the session that
    took the order; the hub cannot read which pull request a link names (I-1). One statement for every order of the
    read's tasks (`_FIXING`) and one for their pull requests, whatever the number of links, orders and tasks
    (ADR-1191)."""
    state = port.bound()
    if state is None or not watched:
        return {link: [] for link in watched}
    rows = connection.execute(_FIXING, {**_TURN_PARAMETERS, "tasks": sorted(set(watched.values()))}).fetchall()
    busy: dict[UUID, set[UUID]] = {}
    for task_id, pull_id in rows:
        busy.setdefault(cast(UUID, task_id), set()).add(cast(UUID, pull_id))
    known = state.pulls(connection, {pull_id for found in busy.values() for pull_id in found})
    named = {task: sorted(ref(known[pull_id]) for pull_id in found if pull_id in known) for task, found in busy.items()}
    return {link: named.get(task, []) for link, task in watched.items()}
