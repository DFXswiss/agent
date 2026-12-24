"""The continuations of the early-stop check as the hub hands them (pull request #2194; ADR-1316 P4).

- `listed`: every continuation the hub ordered (`ordered` of `hub.early_stop_event`, `agent_hub.earlystop.store`) within
  `LIST_WINDOW` that was not delivered, whose session is its open task's newest main session, runs on the requesting
  device, rests at the end of its turn (`idle`) and has started no turn after the case's turn ended (its `turn_seq`, in
  the hub's order of the session's transitions) - a prompt of a person or a wake that came first started that turn, and
  the continuation is then left. The listing reads again what the decision read for `paused` and `stopped`: a session
  that an urgency hold holds, that a person stopped, or whose last turn a person interrupted since the decision is
  listed nothing (Review 2 at 60f3a92). Only while the switch `work_through` is on and only to the device that
  reported the case (`device_id` of the `found` row, `agent_hub.earlystop.outbox`): only a runner that carries this
  change reports an early stop, so the gate needs no runner version, and an older runner, which knows no kind
  `early_stop`, is never listed one; a session that moved to another device since is listed nothing (the job ends such
  a case `superseded`, `agent_hub.earlystop.store.decide`). The text is the hub's (`agent_hub.earlystop.texts`),
  `prompt_id` derived from the case and the session
  (`agent_hub.autofix.delivery.prompt_id`), so a repeated hand-over is the same prompt and the guest takes it once.
  `turn` names the reported turn in the runner's count of the session's turns (`session.stopped_early {turn}`,
  #2310): the device hands the continuation only while, under the session's delivery lock, that turn is still the
  session's newest, so a turn of a person that began and ended between this listing and the hand-over - also text
  typed into the pane - leaves it `held`. A case an older runner reported names no turn, and the field is left out.
- `outcome`: `delivered` appends the case's `delivered` row once (the unique index `early_stop_event_delivered`) with
  its audit row `session.early_stop` (step `delivered`, the device as actor); a repeated report is answered from a
  read and writes nothing (ADR-1191), and the global audit lock of the write is waited for at most `LOCK_WAIT_MS` (a
  held lock answers `503` with `Retry-After`). The device reports a `delivered` the hub did not take again until the
  hub takes it, also once the continuation is no longer listed (`agent_runner.notices.delivery.REPORT_UNLISTED`), and
  the hub takes it whatever the session does now (`_ONE`). `held` and `refused` change nothing. A continuation that is
  not one of the session's on the device is `404 not_found`.

The moved-target check's notices (`agent_hub.notices.moved_target`) are the pattern of this module, line by line.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.autofix.delivery import prompt_id
from agent_hub.crypto.ids import uuid7
from agent_hub.earlystop import store, texts
from agent_hub.errors import HubError, busy
from agent_hub.features import WORK_THROUGH, Switches
from agent_hub.notices import moved_target

KIND = "early_stop"
LINE = texts.LINE
LIST_WINDOW = moved_target.LIST_WINDOW
"""How old an ordered continuation the devices are still listed, the moved-target answers' window of the same job: one
that waited longer is stale."""
_LISTED = (
    "SELECT o.case_id, s.id, o.cause, o.turn FROM hub.session s"
    " CROSS JOIN LATERAL (SELECT e.case_id, f.cause, f.turn, e.at FROM hub.early_stop_event e"
    " JOIN hub.early_stop_event f ON f.id = e.case_id AND f.device_id = %(device)s"
    " WHERE e.session_id = s.id AND e.event = 'ordered' AND e.at > %(since)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.early_stop_event d WHERE d.case_id = e.case_id AND d.event = 'delivered')"
    " AND COALESCE((SELECT w.seq FROM hub.session_transition w WHERE w.session_id = s.id AND w.state = 'working'"
    " ORDER BY w.seq DESC LIMIT 1) < f.turn_seq, true) OFFSET 0) o"
    " WHERE s.device_id = %(device)s AND s.depth = 0 AND s.state = 'idle'"
    " AND (SELECT t.state FROM hub.task t WHERE t.id = s.task_id) <> 'closed'"
    " AND s.id = (SELECT x.id FROM hub.session x WHERE x.task_id = s.task_id AND x.depth = 0"
    " ORDER BY x.created_at DESC, x.id DESC LIMIT 1)"
    " AND NOT EXISTS (SELECT 1 FROM hub.urgency_hold u WHERE u.session_id = s.id AND u.released_at IS NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.audit a WHERE a.session_id = s.id AND a.action = 'session.control'"
    " AND (a.detail->>'action' = 'stop' OR (a.detail->>'action' = 'interrupt' AND a.at >= COALESCE("
    "(SELECT max(w.received_at) FROM hub.session_transition w WHERE w.session_id = s.id AND w.state = 'working'),"
    " '-infinity'::timestamptz))))"
    " ORDER BY o.at, o.case_id LIMIT %(limit)s"
)
"""The continuations of the module docstring, read from the device's live main sessions first, as
`agent_hub.notices.moved_target._LISTED` reads its answers (ADR-1191): a partial index of the device's sessions
(`session_device_live`, or `session_device_occupying` where the planner prefers it) finds the sessions, and for each
one a lateral subquery, kept from being pulled up by `OFFSET 0`, reads its ordered continuations of `LIST_WINDOW` by
`early_stop_event_session` (`session_id`, `at`); the case's `found` row (its reporting device), the task, the delivery
and the newest turn are lookups per row (`tests/platform/hub/earlystop/test_earlystop_plan_timing.py`). The hold, the
stop and the interrupt are the reads of `agent_hub.sessions.failover.HELD_SQL` and of the decision's urgency hold, per
listed session: `urgency_hold_open`, the session's control rows by `audit_session_action` and its newest `working`
transition by `session_transition_working`."""
_ONE = (
    "SELECT f.org_id, f.wg_id, f.task_id, f.session_id, f.rule, f.cause, f.turn_at, f.at, f.turn_seq"
    " FROM hub.early_stop_event o"
    " JOIN hub.early_stop_event f ON f.id = o.case_id JOIN hub.session s ON s.id = o.session_id"
    " WHERE o.case_id = %s AND o.event = 'ordered' AND o.session_id = %s AND s.device_id = %s"
)
"""The continuation of the session on the device, with its case (`found` row), whatever the session does now: the
device reports the delivery after the session took the prompt and works."""
LOCK_WAIT_MS = moved_target.LOCK_WAIT_MS
"""How long the delivery waits for the global audit lock, the moved-target answers' wait of the same write."""
_DELIVERED = "SELECT 1 FROM hub.early_stop_event WHERE case_id = %s AND event = 'delivered'"
_DELIVER = (
    "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, device_id, at)"
    " VALUES (%s, %s, %s, %s, %s, %s, 'delivered', %s, %s)"
    " ON CONFLICT (case_id) WHERE event = 'delivered' DO NOTHING RETURNING id"
)


def listed(connection: Any, device: UUID, limit: int, now: datetime, switches: Switches) -> list[dict[str, Any]]:
    """At most `limit` continuations the device is to hand now (module docstring), the oldest first; none for a `limit`
    below one or while the switch `work_through` is off; only the cases this device reported."""
    if limit < 1 or not switches.enabled(WORK_THROUGH):
        return []
    params = {"device": device, "since": now - LIST_WINDOW, "limit": limit}
    return [
        {
            "id": str(case),
            "kind": KIND,
            "session_id": str(session),
            "prompt_id": str(prompt_id(cast(UUID, case), cast(UUID, session))),
            "text": texts.text(str(cause)),
            "line": LINE,
            "covers": [str(case)],
            **({} if turn is None else {"turn": int(turn)}),  # the reported turn (#2310), none from an older runner
        }
        for case, session, cause, turn in connection.execute(_LISTED, params).fetchall()
    ]


def outcome(
    connection: Any, device: UUID, key: UUID, outcome: str, *, session: UUID, covers: list[UUID], now: datetime
) -> dict[str, Any]:
    """The device's outcome of the continuation `key` handed to `session` (module docstring)."""
    if covers != [key]:
        raise HubError("request_invalid", detail={"pointers": ["/covers"]})
    row = connection.execute(_ONE, (key, session, device)).fetchone()
    if row is None:
        raise HubError("not_found")
    if outcome != "delivered":
        unchanged()
        return {"state": "open"}
    if connection.execute(_DELIVERED, (key,)).fetchone() is not None:
        unchanged()  # a repeated report, answered from a read: nothing is written
        return {"state": "delivered"}
    case = store.Case(key, *row)
    connection.execute(f"SET LOCAL lock_timeout = '{LOCK_WAIT_MS}ms'")
    try:  # the audit row waits for the global audit lock: at most `LOCK_WAIT_MS` (ADR-1191)
        written = connection.execute(
            _DELIVER, (uuid7(), key, case.org_id, case.wg_id, case.task_id, session, device, now)
        ).fetchone()
        if written is None:
            unchanged()  # a report that raced another one wrote the delivery
        else:
            store.audit(connection, case, store.DELIVERED, now, device=device)
    except psycopg.errors.LockNotAvailable as held:
        raise busy() from held
    return {"state": "delivered"}
