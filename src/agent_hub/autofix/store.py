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
- **The responsible task** (`responsible`): over those task links, newest first: the newest open task of a link of the
  task that created the pull request (role `created`, or a link by the title), else the newest open task of a link in
  a working role (`contexts.watch.WORKING_ROLES`), else none.
- **Clean** sets `cleared_at` on every order and outdates an open one. **Conflict**:
  - no responsible task: `blocked/no_task`, bound to the task of the newest link;
  - a fork whose owner has not installed the platform's App (`pulls.APP_SLUG`, I-6): `blocked/fork_unwritable` before
    any order, with the install link as its step (`blocked.step`);
  - a head the session's own operation found unwritable (`OPERATION_CODES`, read by the sweep, `blocked.refusals`) or
    whose wake failed (`wake_failed`, `wake.wake`): no new order for that head (`HEAD_BLOCKED`);
  - else an order (`hub.pr_fix`, `ordered`, priority 1, the text the hub builds with `autofix.instruction`)
    unless one of the same pull request, head and base exists that no clean read cleared (`pr_fix_once`, also against a
    concurrent decision), one of the same head is open, or - for the same head - the newest taken one was ordered less
    than `SAME_HEAD_S` ago, its turn has not ended or the task waits for a person's answer (decision 4). An order not
    handed yet of another head or base is `superseded` by the new one, else `outdated`.
- A blocked occasion is told once per pull request, head and reason (`pr.conflict_unfixable`, `notify`) to the task's
  assignee, else its owner.

Everything is audited `pr.auto_fix {pull_id, event, order_id, reason, code}` on the order's task and counted as
`agent_auto_fix_total{event}` after the commit (`count`). The hub deletes nothing (E-66).
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.features import AUTO_FIX_CONFLICTS, Switches
from agent_hub.notifications import work as notices
from agent_hub.sessions.effects import Effects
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
HEAD_BLOCKED = (*OPERATION_CODES, WAKE_FAILED)
"""The blocked reasons after which no new order is made for that head (a new head is ordered again; sections 6a, 8)."""
REASONS = (FORK_UNWRITABLE, *OPERATION_CODES, NO_TASK, WAKE_FAILED, UNDELIVERED)
"""`contracts/enums/auto-fix-reasons.json`."""
EVENTS = (ORDERED, HANDED, TAKEN, OUTDATED, SUPERSEDED, LOST, BLOCKED, "started", "notified")
PRIORITY = 1
SAME_HEAD_S = 3600
"""For the same head, a new order only when the newest order taken was ordered at least this long ago (decision 4)."""
REHAND_AFTER_S = 300
"""`rehand_after_s` of an order: a device hands a handed order again when its prompt was not taken this long after the
hand-over (the order's prompt ID makes it the same prompt; ADR-1088 section 13)."""
HOLD_S = 900
"""`hold_s` of an order: the longest a device holds a person's prompt back behind a handed priority-1 prompt that was
not taken yet; then the person's prompt is delivered all the same (ADR-1088 section 13)."""
TURN_ENDED = ("idle", "suspended", "failed", "stopped")
"""Session states that end the turn that took an order (`hub.session_transition`)."""
WAITING_PERSON = (
    "(SELECT 1 FROM hub.task_attention a WHERE a.task_id = %s AND a.category = 'needs_decision'"
    " AND a.reason IN ('question', 'approval'))"
)
"""The task waits for a person's answer: its attention record names an open `human.question` or `human.approval`."""
PULL_LOCK = 742181088
"""The advisory lock class of one pull request's auto-fix rows, with `hashtext(pull_id)` (`hold`)."""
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
    task_id: UUID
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


COLUMNS = (
    "id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, reason, text, session_id, started_session_id,"
    " error_code, ordered_at, handed_at, taken_at, ended_at, cleared_at, notified_at"
)


def orders(connection: Connection, pull_id: UUID, *, lock: bool = False) -> list[Order]:
    """The rows of the pull request, newest first."""
    rows = connection.execute(
        f"SELECT {COLUMNS} FROM hub.pr_fix WHERE pull_id = %s ORDER BY ordered_at DESC, id DESC"
        f"{' FOR UPDATE' if lock else ''}",
        (pull_id,),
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


@dataclass
class Decision:
    """One transaction's decisions: who acts, the time, the switches, the effects and the events audited."""

    connection: Connection
    now: datetime
    switches: Switches
    effects: Effects
    actor: tuple[str, UUID | None, UUID | None] = ("hub", None, None)
    events: list[str] = field(default_factory=list)

    def audit(self, order: Order, event: str, code: str | None = None) -> None:
        """`pr.auto_fix` on the order's task (actor `(kind, id, device)`; target the pull request)."""
        kind, actor_id, device = self.actor
        wg = self.connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (order.task_id,)).fetchone()
        append_audit(
            self.connection,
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


def end(decision: Decision, found: Iterable[Order], states: tuple[str, ...], into: str) -> None:
    """End the orders in `states` as `into` (`outdated`, `superseded`), audited."""
    for order in found:
        if order.state in states:
            decision.audit(set_row(decision.connection, order, state=into, ended_at=decision.now), into)


def notify(decision: Decision, order: Order) -> None:
    """Tell a person of a blocked or undelivered occasion once per pull request, head and reason
    (`pr.conflict_unfixable`): the task's assignee, else its owner; `notified_at` is set also when that person reads
    the workgroup no more, so nothing is told in a loop."""
    connection, now = decision.connection, decision.now
    told = connection.execute(
        "SELECT 1 FROM hub.pr_fix WHERE pull_id = %s AND reason = %s AND head_sha = %s AND notified_at IS NOT NULL"
        " AND id <> %s",
        (order.pull_id, order.reason, order.head_sha, order.id),
    ).fetchone()
    if told is None:
        row = cast(
            tuple[Any, ...],
            connection.execute(
                "SELECT id, org_id, wg_id, owner_id, state, state_reason, assignee_id FROM hub.task WHERE id = %s",
                (order.task_id,),
            ).fetchone(),
        )
        task = TaskRow(*row[:6])
        recipient = cast(UUID, row[6] or task.owner_id)
        ref = f"{order.reason}:{order.id}:{order.pull_id}"
        if notices.notify(connection, decision.switches, NOTIFICATION, task, [recipient], actor=None, now=now, ref=ref):
            notices.announce(decision.effects, task.id, now)
    decision.audit(set_row(connection, order, notified_at=now), "notified")


def block(decision: Decision, pull: port.Pull, task_id: UUID, reason: str) -> None:
    """A conflict the hub cannot order: one blocked row per pull request, head and reason, told once."""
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
    notify(decision, row)


def responsible(connection: Connection, tasks: Sequence[port.PullTask]) -> tuple[UUID | None, UUID | None]:
    """The responsible task of a pull request over its task links (module docstring) and the task of its newest link;
    `(None, newest)` without an open one, `(None, None)` without a link."""
    from agent_hub.contexts.watch import WORKING_ROLES  # noqa: PLC0415 - the watch imports this package

    if not tasks:
        return None, None
    newest_first = sorted(tasks, key=lambda link: link.at, reverse=True)
    rows = connection.execute(
        "SELECT id FROM hub.task WHERE id = ANY(%s) AND state <> 'closed'", ([link.task_id for link in tasks],)
    ).fetchall()
    open_tasks = {cast(UUID, row[0]) for row in rows}
    own = [link for link in newest_first if link.role == "created" or link.source == "title"]
    working = [link for link in newest_first if link.role in WORKING_ROLES]
    chosen = next((link.task_id for link in (*own, *working) if link.task_id in open_tasks), None)
    return chosen, newest_first[0].task_id


def task_links(connection: Connection, task_id: UUID) -> list[port.Link]:
    """The links (`hub.pr_link`) the task watches: its own, and those of closed tasks it adopted (ADR-608, the watch's
    rule `contexts.watch.WATCHER`, `WATCHING_TASK`); auto-fix's order of the task stands for its conflict there."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the watch imports this package

    rows = connection.execute(
        f"SELECT l.wg_id, l.epoch, l.tag FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id{watch.WATCHER}"
        f" WHERE {watch.WATCHING_TASK} = %s",
        (task_id,),
    ).fetchall()
    return [(cast(UUID, row[0]), cast(int, row[1]), cast(str, row[2])) for row in rows]


def _turn_ended(connection: Connection, order: Order) -> bool:
    found = connection.execute(
        "SELECT 1 FROM hub.session_transition WHERE session_id = %s AND at >= %s AND state = ANY(%s) LIMIT 1",
        (order.session_id, order.taken_at, list(TURN_ENDED)),
    ).fetchone()
    return found is not None


def _may_order(decision: Decision, found: list[Order], pull: port.Pull, task_id: UUID, stale: set[UUID]) -> bool:
    """No repeats (module docstring; decision 4); `stale` are the orders this decision ends anyway."""
    made = [order for order in found if order.state != BLOCKED and order.id not in stale]
    key = (pull.head_sha, pull.base_sha)
    if any((order.head_sha, order.base_sha) == key and order.cleared_at is None for order in made):
        return False
    same = [order for order in made if order.head_sha == pull.head_sha]
    if any(order.state in OPEN for order in same):
        return False
    taken = next((order for order in same if order.taken_at is not None), None)
    if taken is None:
        return True
    connection = decision.connection
    if taken.ordered_at > decision.now - timedelta(seconds=SAME_HEAD_S) or not _turn_ended(connection, taken):
        return False
    return connection.execute(f"SELECT EXISTS {WAITING_PERSON}", (task_id,)).fetchone() == (False,)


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


def hold(connection: Connection, pull_id: UUID, org_id: UUID, now: datetime, *, wait: bool = False) -> bool:
    """Take the pull request's row of `hub.pr_fix_state` (created first when missing): every writer of `hub.pr_fix`
    takes it before any order row, so the order rows of a pull request have one writer at a time. The decider and the
    sweep never wait (`SKIP LOCKED`: False when another transaction holds it, which then decides); a person's or a
    device's request waits (`wait`). The pull request's advisory lock (`PULL_LOCK`) comes first, tried unless `wait`:
    so no decider waits either for another transaction's row of a pull request it sees for the first time, which that
    transaction has inserted and not committed yet."""
    if not wait:
        tried = connection.execute(
            "SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (PULL_LOCK, str(pull_id))
        ).fetchone()
        if not cast(tuple[bool], tried)[0]:
            return False
    else:
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PULL_LOCK, str(pull_id)))
    connection.execute(
        "INSERT INTO hub.pr_fix_state (pull_id, org_id, version, decided_at) VALUES (%s, %s, 0, %s)"
        " ON CONFLICT (pull_id) DO NOTHING",
        (pull_id, org_id, now),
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
    if not hold(connection, pull.id, pull.org_id, now):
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
        connection.execute(
            "UPDATE hub.pr_fix SET cleared_at = %s WHERE pull_id = %s AND cleared_at IS NULL", (now, pull.id)
        )
        end(decision, found, OPEN, OUTDATED)
        return
    _conflict(decision, pull, tasks, found, installed)


def _conflict(
    decision: Decision, pull: port.Pull, tasks: Sequence[port.PullTask], found: list[Order], installed: bool | None
) -> None:
    """A consistent conflict of a pull request in effect (module docstring, "Conflict")."""
    connection, now = decision.connection, decision.now
    stale = {o.id for o in found if o.state == ORDERED and (o.head_sha, o.base_sha) != (pull.head_sha, pull.base_sha)}
    task_id, newest = responsible(connection, tasks)
    reason = NO_TASK if task_id is None else FORK_UNWRITABLE if pull.head_is_fork and installed is False else None
    if reason is not None:
        end(decision, [o for o in found if o.id in stale], (ORDERED,), OUTDATED)
        block(decision, pull, cast(UUID, task_id or newest), reason)
        return
    refused = any(o.state == BLOCKED and o.reason in HEAD_BLOCKED and o.head_sha == pull.head_sha for o in found)
    order = None
    if not refused and _may_order(decision, found, pull, cast(UUID, task_id), stale):
        order = _insert(connection, pull, {"task_id": task_id, "state": ORDERED, "text": _text(pull)}, now)
    end(decision, [o for o in found if o.id in stale], (ORDERED,), SUPERSEDED if order is not None else OUTDATED)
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


def states(connection: Connection, pull_ids: Iterable[UUID]) -> dict[UUID, dict[str, Any]]:
    """`auto_fix {setting, effective, state, reason, last_ordered_at, order, step}` per pull request (section 10): for
    the repository overview of task `01a273cf` and, through `pull_of_link`, the link reads. While the central state is
    not bound nothing is in effect."""
    wanted = list(dict.fromkeys(pull_ids))
    if not wanted:
        return {}
    state = port.bound()
    known = {} if state is None else state.pulls(connection, wanted)
    linked = {} if state is None else state.tasks_of(connection, wanted)
    settings = dict(
        connection.execute(
            "SELECT pull_id, setting FROM hub.pr_fix_setting WHERE pull_id = ANY(%s)", (wanted,)
        ).fetchall()
    )
    rows = connection.execute(
        f"SELECT DISTINCT ON (pull_id) {COLUMNS}, (SELECT max(o.ordered_at) FROM hub.pr_fix o WHERE"
        " o.pull_id = f.pull_id AND o.state <> 'blocked') FROM hub.pr_fix f WHERE pull_id = ANY(%s)"
        " ORDER BY pull_id, ordered_at DESC, id DESC",
        (wanted,),
    ).fetchall()
    newest = {cast(UUID, row[1]): (Order(*row[:19]), row[19]) for row in rows}
    answer: dict[UUID, dict[str, Any]] = {}
    for pull_id in wanted:
        pull = known.get(pull_id)
        value = settings.get(pull_id, ON)
        order, last = newest.get(pull_id, (None, None))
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


def link_states(
    connection: Connection, wg_id: UUID | str, keys: Iterable[tuple[int, str]]
) -> dict[tuple[int, str], dict[str, Any] | None]:
    """`auto_fix` of each link `(epoch, tag)` of the workgroup through the pull request it maps to (I-3); None for a
    link that maps to none (not a core repository's, or nothing bound)."""
    wanted = [(UUID(str(wg_id)), epoch, tag) for epoch, tag in keys]
    state = port.bound()
    if state is None or not wanted:
        return dict.fromkeys(((epoch, tag) for _wg, epoch, tag in wanted), None)
    mapped = state.pull_of_link(connection, wanted)
    found = states(connection, mapped.values())
    return {(link[1], link[2]): found.get(mapped[link]) if link in mapped else None for link in wanted}


def link_fields(
    connection: Connection, wg_id: UUID | str, keys: Iterable[tuple[int, str]]
) -> dict[tuple[int, str], dict[str, Any]]:
    """The fields auto-fix adds to a link row (ADR-1088 section 13): `pull_id`, the pull request of the central state
    the link maps to (I-3; null while nothing is bound or it maps to none) - a client offers the switch only with one -
    and its `auto_fix` (`link_states`)."""
    wanted = list(keys)
    state = port.bound()
    links = [(UUID(str(wg_id)), epoch, tag) for epoch, tag in wanted]
    mapped = {} if state is None or not links else state.pull_of_link(connection, links)
    shown = link_states(connection, wg_id, wanted)
    return {
        key: {"pull_id": None if link not in mapped else str(mapped[link]), "auto_fix": shown[key]}
        for key, link in zip(wanted, links, strict=True)
    }


def open_links(connection: Connection, keys: Iterable[port.Link]) -> dict[port.Link, bool]:
    """`auto_fix.open` of ADR-608's assignment per link: an order of the task the link is watched for is open
    (`ordered`, `handed`), or taken and its turn has not ended (section 6); the device then hands no conflict notice of
    its own. By task, not by pull request: ADR-1137 maps no link tag to a pull request (I-3)."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the watch imports this package

    wanted = list(dict.fromkeys(keys))
    state = port.bound()
    if state is None or not wanted:
        return dict.fromkeys(wanted, False)
    rows = connection.execute(
        f"SELECT l.wg_id, l.epoch, l.tag, {', '.join('f.' + c.strip() for c in COLUMNS.split(','))}"
        f" FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id{watch.WATCHER}"
        f" JOIN hub.pr_fix f ON f.task_id = {watch.WATCHING_TASK} AND f.state IN ('ordered', 'handed', 'taken')"
        " WHERE (l.wg_id, l.epoch, l.tag) IN (SELECT * FROM unnest(%s::uuid[], %s::int[], %s::text[]))",
        ([link[0] for link in wanted], [link[1] for link in wanted], [link[2] for link in wanted]),
    ).fetchall()
    busy: set[port.Link] = set()
    for row in rows:
        order = Order(*row[3:])
        if order.state in OPEN or not _turn_ended(connection, order):
            busy.add((cast(UUID, row[0]), cast(int, row[1]), cast(str, row[2])))
    return {link: link in busy for link in wanted}
