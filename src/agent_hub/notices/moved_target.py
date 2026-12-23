"""The answers of the moved-target check as the hub hands them (ADR-497; ADR-1316 P9, decision D-5, and P4).

- `listed`: every answer the hub ordered (`ordered` of `hub.moved_target_event`, `agent_hub.movedtarget.store`) within
  `LIST_WINDOW` that was not delivered, whose session is its open task's newest main session, runs on the requesting
  device, has ended its turn (`idle`, `suspended`) and has started no turn after the case's turn ended (its
  `turn_seq`, in the hub's order of the session's transitions, never a clock) - a prompt of a person that came first
  started that turn, and the answer is then left. Only to a runner of `MOVED_TARGET_RUNNER` or
  later: an older runner knows no kind `moved_target` and still checks its own sessions itself, so no session is
  answered twice. The text is the hub's (`agent_hub.movedtarget.texts`), `prompt_id` derived from the case and the
  session (`agent_hub.autofix.delivery.prompt_id`), so a repeated hand-over is the same prompt and the guest takes it
  once.
- `outcome`: `delivered` appends the case's `delivered` row once (the unique index `moved_target_event_delivered`)
  with its audit row `session.moved_target` (step `delivered`, the device as actor); a repeated report is answered
  from a read and writes nothing (ADR-1191), and the global audit lock of the write is waited for at most
  `LOCK_WAIT_MS` (a held lock answers `503` with `Retry-After`). The device reports a `delivered` the hub did not take
  again until the hub takes it, also once the answer is no longer listed - the session took the prompt and works -
  (`agent_runner.notices.delivery.REPORT_UNLISTED`), and the hub takes it whatever the session does now (`_ONE`), so
  the session's audit names the delivery. The bound of answers in a row does not hang on that report: a next case
  waits for it up to `agent_hub.movedtarget.store.DELIVERY_HOLD_MAX` after the answer was ordered and then counts the
  answer as delivered (`agent_hub.movedtarget.store.answers_in_row`). `held`
  and `refused` change nothing - the answer stays listed while it holds. An answer that is not one of the session's on
  the device is `404 not_found`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.autofix.delivery import prompt_id
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError, busy
from agent_hub.movedtarget import store, texts

KIND = "moved_target"
LINE = texts.LINE
MOVED_TARGET_RUNNER = 20
"""The first runner version that hands notices of this kind and no longer checks its sessions itself: the version its
raise file `runner_raises/PR-1970.json` gives (ADR-1299, amendment of 2026-12-22), the ninth raise file after the
frozen 11 in merge order (`tests/platform/hub/movedtarget/test_movedtarget.py`); 12 to 19 are the raise files develop
merged before it - `ADR-2020.json`, `ADR-1914.json`, `PR-2143.json`, `ADR-1776.json`, `PR-1979.json`, `ADR-1939.json`,
`PR-2098.json` and `ADR-820.json` -, whose runners still check their sessions themselves."""
LIST_WINDOW = timedelta(hours=6)
"""How old an ordered answer the devices are still listed: one that waited longer is stale."""
_RUNNER = "SELECT COALESCE(runner_version >= %s, false) FROM hub.device WHERE id = %s"
_NAMES = (
    "SELECT p.id::text, r.full_name, p.number FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.id = ANY(%s::uuid[])"
)
"""The repository and number of the core pull requests an answer names by their rows (`heads`, ADR-1137; a row of
`hub.core_pull` is never deleted, E-66)."""
_LISTED = (
    "SELECT o.case_id, s.id, o.heads FROM hub.session s"
    " CROSS JOIN LATERAL (SELECT e.case_id, e.heads, e.at FROM hub.moved_target_event e"
    " JOIN hub.moved_target_event f ON f.id = e.case_id"
    " WHERE e.session_id = s.id AND e.event = 'ordered' AND e.at > %(since)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.moved_target_event d WHERE d.case_id = e.case_id AND d.event = 'delivered')"
    " AND COALESCE((SELECT w.seq FROM hub.session_transition w WHERE w.session_id = s.id AND w.state = 'working'"
    " ORDER BY w.seq DESC LIMIT 1) < f.turn_seq, true) OFFSET 0) o"
    " WHERE s.device_id = %(device)s AND s.depth = 0 AND s.state IN ('idle', 'suspended')"
    " AND (SELECT t.state FROM hub.task t WHERE t.id = s.task_id) <> 'closed'"
    " AND s.id = (SELECT x.id FROM hub.session x WHERE x.task_id = s.task_id AND x.depth = 0"
    " ORDER BY x.created_at DESC, x.id DESC LIMIT 1)"
    " ORDER BY o.at, o.case_id LIMIT %(limit)s"
)
"""The answers of the module docstring, read from the device's live main sessions first, whatever the planner
estimates (ADR-1191): the partial index `session_device_live` finds them, and for each one a lateral subquery, kept
from being pulled up by `OFFSET 0`, reads its ordered answers of `LIST_WINDOW` by `moved_target_event_session`
(`session_id`, `at`); the task, the delivery and the newest turn are lookups per row. So the answers of other devices
and the decided cases of the table, which grows without bound (E-66), are never read, in a custom and in a generic plan
alike (`tests/platform/hub/movedtarget/test_movedtarget_plan_timing.py`)."""
_ONE = (
    "SELECT f.org_id, f.wg_id, f.task_id, f.session_id, f.rule, f.turn_at, f.at, f.turn_seq"
    " FROM hub.moved_target_event o"
    " JOIN hub.moved_target_event f ON f.id = o.case_id JOIN hub.session s ON s.id = o.session_id"
    " WHERE o.case_id = %s AND o.event = 'ordered' AND o.session_id = %s AND s.device_id = %s"
)
"""The answer of the session on the device, with its case (`found` row), whatever the session does now: the device
reports the delivery after the session took the prompt and works."""
LOCK_WAIT_MS = 50
_DELIVERED = "SELECT 1 FROM hub.moved_target_event WHERE case_id = %s AND event = 'delivered'"
_DELIVER = (
    "INSERT INTO hub.moved_target_event (id, case_id, org_id, wg_id, task_id, session_id, event, device_id, at)"
    " VALUES (%s, %s, %s, %s, %s, %s, 'delivered', %s, %s)"
    " ON CONFLICT (case_id) WHERE event = 'delivered' DO NOTHING RETURNING id"
)


def listed(connection: Any, device: UUID, limit: int, now: datetime) -> list[dict[str, Any]]:
    """At most `limit` answers the device is to hand now (module docstring), the oldest first; none for a `limit`
    below one or a runner before `MOVED_TARGET_RUNNER`."""
    if limit < 1:
        return []
    newer = connection.execute(_RUNNER, (MOVED_TARGET_RUNNER, device)).fetchone()
    if newer is None or not newer[0]:
        return []
    params = {"device": device, "since": now - LIST_WINDOW, "limit": limit}
    rows = connection.execute(_LISTED, params).fetchall()
    ids = sorted({head["id"] for _case, _session, heads in rows for head in heads})
    found = connection.execute(_NAMES, (ids,)).fetchall() if ids else []
    names = {row[0]: {"repo": row[1], "number": row[2]} for row in found}
    return [
        {
            "id": str(case),
            "kind": KIND,
            "session_id": str(session),
            "prompt_id": str(prompt_id(cast(UUID, case), cast(UUID, session))),
            "text": texts.text([names[head["id"]] for head in heads]),
            "line": LINE,
            "covers": [str(case)],
        }
        for case, session, heads in rows
    ]


def outcome(
    connection: Any, device: UUID, key: UUID, outcome: str, *, session: UUID, covers: list[UUID], now: datetime
) -> dict[str, Any]:
    """The device's outcome of the answer `key` handed to `session` (module docstring)."""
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
