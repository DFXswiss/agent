"""Start failures of a device (rule E-78 point 6: when work fails on a device the hub gives it to another one).

The hub counts what failed to *start* on a device - not what a session or a job did once it ran:

- **sessions** that ended `failed` with a start cause (`START_CAUSES`: the VM, the sandbox, the agent or the guest
  did not come up, the runner set the VM aside, the first prompt could not be delivered, or the hub's watchdog
  ended a start that hung, `stalled`) before
  they ever worked (`first_working_at` NULL);
- **work VM starts**: sessions with a `workvm.request` operation on the device that ended `failed` with
  `upstream_error` - the runner's answer when the clone, boot or resume of the VM failed
  (`agent_runner.workvm.manager`, where it also counts the start failure), and the runner's operation pipeline's
  answer to everything else that went wrong unexpectedly in the request (`agent_runner.operations.pipeline`): an
  exception of the executor that is no `OperationFailed` (for example `workvm_gone` when the scope's VM was found
  `starting` or being deleted), and an `OperationFailed` whose code is outside the closed list, which
  `extensions.known_code` replaces by `upstream_error` (for example `unavailable` when the declaration of a
  `command` could not be read from the session's workspace). All count on purpose: each time the device did not give
  the session the work VM it asked for, the code cannot tell them apart, and since a session counts once, a device
  is excluded only when three sessions met it within the window. `workvm_unavailable` does not count: the
  runner answers it when it started nothing (work VMs not switched on, image or boundary not ready, the volume
  away), and also to a resume whose start failed while the volume of the slot homes was away or its instance could
  not be confirmed gone - then it keeps the VM stopped with its disk (`_start_stopped`, `_resume_held`). Both are a
  state of the device's setup the hub does not count; the runner's own alert `agent-runner-vm-start-failed` still
  fires on the latter.

`START_WINDOW_SECONDS` back from the hub's clock, each session at most once. Two consequences:

1. **The next attempt goes elsewhere** (`avoided`): the platform's attempt after a start failure
   (`agent_hub.sessions.recovery`, `session.recovery_of` with a cause of `START_CAUSES`) avoids the device the failed
   session was placed on - `agent_hub.scheduler.core.choose(avoid=...)` takes another eligible device and comes back
   to that one only when no other device is eligible. The attempt after a resume the hub's watchdog ended
   (`STALLED_RESUME`, task 01a29cae of 2026-12-22) avoids the device the same way, also when that session had worked;
   it is no start failure and is not counted.
2. **A failing device takes no new work** (`failing`): a device with at least `FAILING_THRESHOLD` start failures in
   the window is no candidate for a placement - a new session, and the targets of ADR-631
   (`agent_hub.capacity.room.eligible`: a move, a child) - while a device that passed the points before
   has fewer (`agent_hub.scheduler.core.judge`, reason `failing(<n>)`), and the hub's textfile reports the count per
   device (`agent_hub_device_start_failures`), on which the alert rule `agent-hub-device-start-failing`
   (`deploy/monitoring/alerting/agent-platform.yaml`) fires. With fewer failures in the window it takes work again by
   itself; nothing is stored for it (KONZEPT E-66: the counts are read from the rows that are kept anyway).
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
START_CAUSES = (
    "vm_start_failed",
    "sandbox_failed",
    "agent_start_failed",
    "guest_unreachable",
    "vm_set_aside",
    "delivery_failed",
    "stalled",
)
"""Session failure reasons of a start that did not come up (`contracts/enums/session-failure-reasons.json`): the ones
the runner reports - `delivery_failed` too, which it reports only while the session is still in its start chain, when
the first prompt could not be handed to the agent (`agent_runner.prompts.session_state`) - and `stalled`, with
which the hub's watchdog ends a start that does not end on an online device (`agent_hub.failover.watchdog`). Each
counts only before the session ever worked (`first_working_at` NULL), so a stalled resume of a session that worked is
no start failure. Not here: `model_outdated`, with which the hub ends a start waiting on a device that does not run
the task's chosen model when the model is chosen (`agent_hub.models.choice.replace_outdated`) - the device did not
fail, and tasks without a model keep going to it."""
WORKVM_START_FAILED = "upstream_error"
"""The error code of a `workvm.request` whose VM the runner tried and failed to start, or that went wrong
unexpectedly - an executor exception or a code outside the closed list (module docstring)."""
START_WINDOW_SECONDS = 1800
"""How far back start failures count: long enough for a device that keeps failing, short enough for one that was
repaired to take work again by itself."""
FAILING_THRESHOLD = 3
"""Start failures in the window from which a device takes no new work while another device is eligible."""

FAILURES_SQL = (
    "SELECT device_id::text, count(*) FROM ("
    " SELECT f.device_id, f.id FROM hub.session f WHERE f.state = 'failed' AND f.first_working_at IS NULL"
    " AND f.device_id IS NOT NULL"
    " AND f.ended_at >= %(start_since)s AND f.state_reason = ANY(%(start_causes)s) AND {sessions}"
    " UNION"
    " SELECT o.device_id, o.session_id FROM hub.operation o WHERE o.type = 'workvm.request' AND o.state = 'failed'"
    f" AND o.error_code = '{WORKVM_START_FAILED}' AND o.finished_at >= %(start_since)s AND {{operations}}"
    ") failed GROUP BY device_id ORDER BY device_id"
)
"""SQL of the start failures per device in the window (the partial indexes of migration
`20261211210149_device_start_failures`, whose predicates are written as the same constants, so the planner uses them
in every plan mode): one per session - a session whose start failed and whose work VM requests failed too, or that
asked for a work VM several times after failed starts (the answer is `retryable`), counts once (`UNION` of device and
session)."""
PRESENT = "{column} IN (SELECT d.id FROM hub.device d WHERE d.state <> 'removed')"
"""The restriction of the textfile's count to devices that are not removed (their series ends with the removal)."""


def params(now: datetime) -> dict[str, Any]:
    """The named parameters of `FAILURES_SQL` at the hub time `now`."""
    return {
        "start_causes": list(START_CAUSES),
        "start_since": now - timedelta(seconds=START_WINDOW_SECONDS),
    }


def failures(connection: Connection, now: datetime, devices: Collection[str] | None = None) -> dict[str, int]:
    """The devices with at least one start failure in the window and their counts, by device ID: of `devices` (the
    candidates of a placement), or of every device that is not removed (the textfile)."""
    found = params(now)
    if devices is None:
        query = FAILURES_SQL.format(
            sessions=PRESENT.format(column="f.device_id"), operations=PRESENT.format(column="o.device_id")
        )
    else:
        if not devices:
            return {}
        query = FAILURES_SQL.format(
            sessions="f.device_id = ANY(%(devices)s::uuid[])", operations="o.device_id = ANY(%(devices)s::uuid[])"
        )
        found["devices"] = sorted(devices)
    return {str(row[0]): int(row[1]) for row in connection.execute(query, found).fetchall()}


STALLED_RESUME = (
    "(s.recovery_cause = 'stalled' AND (SELECT p.state FROM hub.session_transition p WHERE p.session_id = f.id"
    " ORDER BY p.seq DESC OFFSET 1 LIMIT 1) = 'resuming')"
)
"""SQL over the attempt `s` and the session `f` it recovers: the hub's watchdog ended `f` in a resume that did not
come back (`stalled`, the transition before its failure `resuming`; the primary key of `hub.session_transition`)."""


def avoided(connection: Connection, session_id: UUID | str) -> str | None:
    """The device a waiting attempt avoids: the device of the session it recovers when that one failed to start - a
    start cause before it ever worked (module docstring, point 1) - or when its resume on that device never came back
    (`STALLED_RESUME`, task 01a29cae of 2026-12-22: the device was online and the hub's attempt went to it again);
    None for every other session, also for the attempt after a session that worked and then lost its guest. A stalled
    resume avoids the device but is no start failure: the device's count (`failures`) is unchanged."""
    row = connection.execute(
        "SELECT f.device_id FROM hub.session s JOIN hub.session f ON f.id = s.recovery_of"
        " WHERE s.id = %s AND f.device_id IS NOT NULL"
        f" AND ((s.recovery_cause = ANY(%s) AND f.first_working_at IS NULL) OR {STALLED_RESUME})",
        (session_id, list(START_CAUSES)),
    ).fetchone()
    return None if row is None else str(row[0])
