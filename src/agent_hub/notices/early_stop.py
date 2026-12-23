"""The continuations of the early-stop check as the hub hands them (pull request #2194; ADR-1316 P4).

- `listed`: every continuation the hub ordered (`ordered` of `hub.early_stop_event`, `agent_hub.earlystop.store`) within
  `LIST_WINDOW` that was not delivered, whose session is its open task's newest main session, runs on the requesting
  device, rests at the end of its turn (`idle`) and has started no turn after the case's turn ended (its `turn_seq`, in
  the hub's order of the session's transitions) - a prompt of a person or a wake that came first started that turn, and
  the continuation is then left. Only while the switch `work_through` is on and only to a runner of
  `EARLY_STOP_RUNNER` or later: an older runner knows no kind `early_stop` and would drop it. The text is the hub's
  (`agent_hub.earlystop.texts`), `prompt_id` derived from the case and the session
  (`agent_hub.autofix.delivery.prompt_id`), so a repeated hand-over is the same prompt and the guest takes it once.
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
EARLY_STOP_RUNNER = 22
"""The first runner version that hands notices of this kind: the version its raise file
`runner_raises/ADR-2194.json` gives (ADR-1299, amendment of 2026-12-22), the eleventh raise file after the frozen 11 in
merge order; 12 to 21 are the raise files develop merged before it, the last `PR-2029.json`. The guard's own merge order
pins it (`tests/platform/test_runner_raises_guard.py`, `GATES`): should another raise file merge first, that test fails
until this number and the texts that name 22 follow the position of this file."""
LIST_WINDOW = moved_target.LIST_WINDOW
"""How old an ordered continuation the devices are still listed, the moved-target answers' window of the same job: one
that waited longer is stale."""
_RUNNER = "SELECT COALESCE(runner_version >= %s, false) FROM hub.device WHERE id = %s"
_LISTED = (
    "SELECT o.case_id, s.id, o.cause FROM hub.session s"
    " CROSS JOIN LATERAL (SELECT e.case_id, f.cause, e.at FROM hub.early_stop_event e"
    " JOIN hub.early_stop_event f ON f.id = e.case_id"
    " WHERE e.session_id = s.id AND e.event = 'ordered' AND e.at > %(since)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.early_stop_event d WHERE d.case_id = e.case_id AND d.event = 'delivered')"
    " AND COALESCE((SELECT w.seq FROM hub.session_transition w WHERE w.session_id = s.id AND w.state = 'working'"
    " ORDER BY w.seq DESC LIMIT 1) < f.turn_seq, true) OFFSET 0) o"
    " WHERE s.device_id = %(device)s AND s.depth = 0 AND s.state = 'idle'"
    " AND (SELECT t.state FROM hub.task t WHERE t.id = s.task_id) <> 'closed'"
    " AND s.id = (SELECT x.id FROM hub.session x WHERE x.task_id = s.task_id AND x.depth = 0"
    " ORDER BY x.created_at DESC, x.id DESC LIMIT 1)"
    " ORDER BY o.at, o.case_id LIMIT %(limit)s"
)
"""The continuations of the module docstring, read from the device's live main sessions first, as
`agent_hub.notices.moved_target._LISTED` reads its answers (ADR-1191): a partial index of the device's sessions
(`session_device_live`, or `session_device_occupying` where the planner prefers it) finds the sessions, and for each
one a lateral subquery, kept from being pulled up by `OFFSET 0`, reads its ordered continuations of `LIST_WINDOW` by
`early_stop_event_session` (`session_id`, `at`); the task, the delivery and the newest turn are lookups per row
(`tests/platform/hub/earlystop/test_earlystop_plan_timing.py`)."""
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
    below one, while the switch `work_through` is off or for a runner before `EARLY_STOP_RUNNER`."""
    if limit < 1 or not switches.enabled(WORK_THROUGH):
        return []
    newer = connection.execute(_RUNNER, (EARLY_STOP_RUNNER, device)).fetchone()
    if newer is None or not newer[0]:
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
        }
        for case, session, cause in connection.execute(_LISTED, params).fetchall()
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
