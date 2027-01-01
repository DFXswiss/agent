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
  is excluded only when three sessions met it within the window. `workvm_unavailable` alone does not count: the
  runner answers it when it started nothing (work VMs not switched on, image or boundary not ready, the volume
  away), and also to a resume whose start failed while the volume of the slot homes was away or its instance could
  not be confirmed gone - then it keeps the VM stopped with its disk (`_start_stopped`, `_resume_held`) - and to a
  new VM whose start failed because the network boundary did not hold (`_boot`, #3224). All of them are a
  state of the device's setup the hub does not count; the runner's own alert `agent-runner-vm-start-failed` still
  fires on the starts that failed;
- **placed VMs that started and never answered** (`PLACED_SQL`; the outage of 2026-12-31): sessions whose work VM or
  test VM the hub placed on the device (`hub.work_placement`, its `target`), where the VM started (`started_at`), and
  whose source then gave it up (`cancelled` with `GIVEN_UP`, the word of every end that is no release, no end of the
  session or task and no restart) while a `workvm.request` or `test.run` of that session ran that failed
  `PLACED_UNANSWERED`. The source's runner ends a start that way when the VM it was told runs does not open its task
  volume or the start does not reach its caller (`agent_runner.workvm.manager`, `obtain`). The request's own row
  names the session's device and a code that also stands for a start that began nothing, so the failure counted
  nowhere: on 2026-12-31 about two of three such starts failed for hours on every device and each device showed no
  failure. It counts for the target on purpose, as `upstream_error` does for the device of the request: the device
  did not give the session the VM, and the rows cannot tell a device whose runner does not answer from a hub that
  admits the stream of the first call too late. When every device fails that way, consequence 2 leaves none out, and
  the count and its alert show the outage on each;
- **starts without a model access because of the device** (`ACCESS_CAUSES`, task 01a29cae, the incident of
  2026-12-22): sessions that ended `failed` with `model_access_unavailable` or `combination_unavailable` before they
  ever worked, whose newest access decision on that device named no access, held no eligible subscription and excluded
  at least one because the device's runner refused it for a reason of the device (`DEVICE_REFUSALS`: it does not hold
  or cannot open the record; `DEVICE_ACCESS`). On 2026-12-22 the hub placed every new session for six hours on one
  device whose runner refused every subscription of the organization (`wrap_unauthorized`); each failed at once, none
  counted here, so the device stayed the emptiest candidate. A session without an access for a reason of its own (no
  subscription released, all used up, a record the hub's verdict does not verify, a pin no access serves, a refusal
  of the runner any device would make) does not count.

`START_WINDOW_SECONDS` back from the hub's clock, each session at most once. Two consequences:

1. **The next attempt goes elsewhere** (`avoided`): the platform's attempt after a start failure
   (`agent_hub.sessions.recovery`, `session.recovery_of` with a cause of `START_CAUSES`, or of `ACCESS_CAUSES` whose
   failed session's decision names a reason of the device, `DEVICE_ACCESS`) avoids the device the failed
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
   itself; nothing is stored for it (KONZEPT E-66: the counts are read from the rows that are kept anyway). The device
   lists show it like the capacity warning (`state_json`: `start_failures` of every row of `GET /v1/orgs/{org}/devices`
   and `GET /v1/platform/fleet`, task 01a29cae).
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.models.limits import RUNNER_REFUSED_TIME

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
PLACED_TYPES = ("workvm.request", "test.run")
"""The operations that start a VM the hub may place on another device: the work VM and the test VM of a run."""
PLACED_UNANSWERED = "workvm_unavailable"
"""The error code of such an operation whose placed VM started and never reached its session (module docstring). Alone
it counts nothing: only together with a placement that started and was given up meanwhile (`PLACED_SQL`)."""
GIVEN_UP = "stopped"
"""`hub.work_placement.reason` of a placement its source ended for a cause the hub's route does not name
(`agent_hub.workplace.store.REASON_CANCEL`; `agent_runner.workvm.placed_source.CANCEL_REASONS` maps every teardown
that is no release, no end of the session or task and no restart to it, the failed start among them)."""
PLACED_SQL = (
    "SELECT p.target AS device_id, p.session_id AS id FROM hub.work_placement p"
    f" WHERE p.state = 'cancelled' AND p.reason = '{GIVEN_UP}' AND p.started_at IS NOT NULL"
    " AND p.ended_at >= %(start_since)s AND {placements}"
    " AND EXISTS (SELECT 1 FROM hub.operation o WHERE o.session_id = p.session_id"
    f" AND o.type IN ({', '.join(repr(kind) for kind in PLACED_TYPES)}) AND o.state = 'failed'"
    f" AND o.error_code = '{PLACED_UNANSWERED}' AND o.created_at <= p.started_at"
    " AND o.created_at >= p.started_at - %(request_span)s AND o.finished_at >= p.started_at"
    " AND o.finished_at >= p.ended_at - %(given_up_within)s)"
)
"""SQL of the sessions whose placed VM started on a device and was given up inside a failed start (module docstring):
the placements of the device given up in the window (partial index `work_placement_given_up` of migration
`20261231202800_placed_start_failures`, whose predicate is written as the same constants), each with one probe of its
session's failed starts without an answer (partial index `operation_placed_unanswered` of migration
`20270101001218_placed_unanswered_requests`, likewise) for one that was under way when the VM started. A VM given up
for another cause - a larger one replaced it, its keep time passed, a test run ended - has no such operation around
its start and does not count, and neither does a VM that started while an unrelated start of its session was failing
and was given up long after that one had ended (`GIVEN_UP_WITHIN_SECONDS`): the source gives the VM of a failed start
up before it answers the request. Every normal end of a placed test VM is such a row as well, and for it the probe finds
nothing: it reads the session's failed starts of `REQUEST_SPAN_SECONDS` before the start only, inside that index, not
the session's other operations and not its whole history."""
REQUEST_SPAN_SECONDS = 7200
"""How long before the start of its placed VM a request may have been made to count as the start that was given up:
above the time a request waits for a VM and the 90 minutes a test VM lives, so no request that was under way is
left out, and it bounds the probe of `PLACED_SQL` to the session's operations of that time."""
GIVEN_UP_WITHIN_SECONDS = 900
"""How long after the failed request ended its placed VM may have been given up to count: the source ends the VM before
it answers the request (`agent_runner.workvm.manager`, `obtain`), but a hub that does not take that end - the trouble
the count is to show - hears it again only from the source's pass once a minute (`agent_runner.workvm.tasks`), so the
end may be stored minutes after the answer; this covers about fifteen such passes. A VM that lived on longer after the
request had failed belongs to another start. Inside this time the rows cannot tell the two apart: a VM that started
while an unrelated start of its session was failing and ended within it counts as well, which the threshold of
several sessions tempers."""
START_WINDOW_SECONDS = 1800
"""How far back start failures count: long enough for a device that keeps failing, short enough for one that was
repaired to take work again by itself."""
FAILING_THRESHOLD = 3
"""Start failures in the window from which a device takes no new work while another device is eligible."""
ACCESS_CAUSES = ("model_access_unavailable", "combination_unavailable")
"""Session failure reasons of a start without a model access (`agent_hub.models.access`): a start failure of the
device only when its access decision names a reason of the device (`DEVICE_ACCESS`, module docstring)."""
DEVICE_REFUSALS = ("missing", "unreadable", "record_invalid")
"""The reasons of the runner's own check (`agent_runner.model.orders`, kept as the `reason` of a `runner_refused`
limit by `agent_hub.models.limits.refuse`) that lie with the device: it does not hold or cannot open the record
(`missing`, `unreadable` - on 2026-12-22 a record the runner refused with `wrap_unauthorized` is no entry of its pool,
`agent_runner.model.ordered._missing`) or finds it invalid. Not here: `token_expired` (the record's token),
`not_released` and `logs_read` (the release and the task), `sealed_use` (the record's sealed use does not name the
organization, `agent_runner.model.operator.sealed_allows`), `model_not_served` (the model) and `order_invalid` (the
hub's order) - each would fail on any device (Reviews 2 of #1992 at 65f84c2b and 2ad3a6fc). `not_eligible` of the
access decision does not count either: it also names a record the hub's verdict does not verify
(`agent_hub.models.access._shared`), and a device without the owner's key is no candidate of the placement while another
holds it (`agent_hub.scheduler.reach.lacking`)."""
DEVICE_ACCESS = (
    "EXISTS (SELECT 1 FROM (SELECT o.device_id, o.kind, o.candidates, o.decided_at FROM hub.access_decision o"
    " WHERE o.session_id = {session}.id ORDER BY o.seq DESC LIMIT 1) n"
    " WHERE n.device_id = {session}.device_id AND n.kind IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(n.candidates) c WHERE (c->>'eligible')::boolean)"
    " AND EXISTS (SELECT 1 FROM jsonb_array_elements(n.candidates) c JOIN hub.access_limit l"
    " ON l.access_key = c->>'key'"
    " AND l.kind = 'runner_refused' AND l.device_id = n.device_id AND l.reason = ANY(%(device_refusals)s)"
    " AND l.at <= n.decided_at AND l.at >= n.decided_at - %(refused_for)s AND l.until > n.decided_at"
    " AND (l.ended_at IS NULL OR l.ended_at > n.decided_at)"
    " WHERE c->>'reason' = 'runner_refused'))"
)
"""SQL over a session row `{session}`: the session's newest access decision was made on its device, named no access,
held no eligible subscription and excluded one because the device's runner refused it for a reason of the device
(`DEVICE_REFUSALS`): a `runner_refused` limit of that access on that device, with such a reason, that held when the
decision was made. Only the organization's subscriptions, of either agent program, are candidates of that kind: the
owner's own record the runner refuses is never a logged candidate (`agent_hub.models.access`, its own step ends
`unusable`), and point 2a of the placement keeps such a session off the device
(`agent_hub.scheduler.reach._OWN_REFUSED`). An own record that is dead as well - its provider refused it or it needs a
login - is logged as refused: the candidate `own` with the reason `blocked` or `token` (`access.Reader.logged`), never
`runner_refused`, so it counts as no failure of the device either. Read by the unique index `(session_id, seq)` of
`hub.access_decision` and `access_limit_key` between the decision and
`agent_hub.models.limits.RUNNER_REFUSED_TIME` before it - every refusal holds that long (`limits.refuse`), so the read
stays within the refusals of that time, however long the key's history is."""

FAILURES_SQL = (
    "SELECT device_id::text, count(*) FROM ("
    " SELECT f.device_id, f.id FROM hub.session f WHERE f.state = 'failed' AND f.first_working_at IS NULL"
    " AND f.device_id IS NOT NULL"
    " AND f.ended_at >= %(start_since)s AND f.state_reason = ANY(%(start_causes)s) AND {sessions}"
    " UNION"
    " SELECT f.device_id, f.id FROM hub.session f WHERE f.state = 'failed' AND f.first_working_at IS NULL"
    " AND f.device_id IS NOT NULL"
    " AND f.ended_at >= %(start_since)s AND f.state_reason = ANY(%(access_causes)s) AND {sessions} AND "
    + DEVICE_ACCESS.format(session="f")
    + " UNION"
    " SELECT o.device_id, o.session_id FROM hub.operation o WHERE o.type = 'workvm.request' AND o.state = 'failed'"
    f" AND o.error_code = '{WORKVM_START_FAILED}' AND o.finished_at >= %(start_since)s AND {{operations}}"
    " UNION " + PLACED_SQL + ") failed GROUP BY device_id ORDER BY device_id"
)
"""SQL of the start failures per device in the window (the partial indexes of migration
`20261211210149_device_start_failures`, whose predicates are written as the same constants, so the planner uses them
in every plan mode; `PLACED_SQL` for the placed VMs): one per session - a session whose start failed and whose work VM
requests failed too, or that asked for a work VM several times after failed starts (the answer is `retryable`), counts
once (`UNION` of device and session); a session whose placed VMs were given up on several devices counts once on
each."""
PRESENT = "{column} IN (SELECT d.id FROM hub.device d WHERE d.state <> 'removed')"
"""The restriction of the textfile's count to devices that are not removed (their series ends with the removal)."""


def params(now: datetime) -> dict[str, Any]:
    """The named parameters of `FAILURES_SQL` at the hub time `now`."""
    return {
        "start_causes": list(START_CAUSES),
        "access_causes": list(ACCESS_CAUSES),
        "device_refusals": list(DEVICE_REFUSALS),
        "refused_for": RUNNER_REFUSED_TIME,
        "request_span": timedelta(seconds=REQUEST_SPAN_SECONDS),
        "given_up_within": timedelta(seconds=GIVEN_UP_WITHIN_SECONDS),
        "start_since": now - timedelta(seconds=START_WINDOW_SECONDS),
    }


def failures(connection: Connection, now: datetime, devices: Collection[str] | None = None) -> dict[str, int]:
    """The devices with at least one start failure in the window and their counts, by device ID: of `devices` (the
    candidates of a placement), or of every device that is not removed (the textfile)."""
    found = params(now)
    if devices is None:
        query = FAILURES_SQL.format(
            sessions=PRESENT.format(column="f.device_id"),
            operations=PRESENT.format(column="o.device_id"),
            placements=PRESENT.format(column="p.target"),
        )
    else:
        if not devices:
            return {}
        query = FAILURES_SQL.format(
            sessions="f.device_id = ANY(%(devices)s::uuid[])",
            operations="o.device_id = ANY(%(devices)s::uuid[])",
            placements="p.target = ANY(%(devices)s::uuid[])",
        )
        found["devices"] = sorted(devices)
    return {str(row[0]): int(row[1]) for row in connection.execute(query, found).fetchall()}


def state_json(count: int) -> dict[str, Any]:
    """`start_failures` of a device row of the device lists (`contracts/common.json#/$defs/device_start_failures`,
    consequence 2 of the module docstring): the device's start failures in the window and whether they take it out of
    the placement (`failing`, at least `FAILING_THRESHOLD`; the scheduler places there only while every other eligible
    device fails as well), with the threshold and the window, so no client judges the count a second time."""
    return {
        "count": count,
        "failing": count >= FAILING_THRESHOLD,
        "threshold": FAILING_THRESHOLD,
        "window_seconds": START_WINDOW_SECONDS,
    }


STALLED_RESUME = (
    "(s.recovery_cause = 'stalled' AND (SELECT p.state FROM hub.session_transition p WHERE p.session_id = f.id"
    " ORDER BY p.seq DESC OFFSET 1 LIMIT 1) = 'resuming')"
)
"""SQL over the attempt `s` and the session `f` it recovers: the hub's watchdog ended `f` in a resume that did not
come back (`stalled`, the transition before its failure `resuming`; the primary key of `hub.session_transition`)."""


def avoided(connection: Connection, session_id: UUID | str) -> str | None:
    """The device a waiting attempt avoids: the device of the session it recovers when that one failed to start - a
    start cause before it ever worked, or a start without a model access because of the device (`ACCESS_CAUSES` with
    `DEVICE_ACCESS`; module docstring, point 1) - or when its resume on that device never came back (`STALLED_RESUME`,
    task 01a29cae of 2026-12-22: the device was online and the hub's attempt went to it again); None for every other
    session, also for the attempt after a session that worked and then lost its guest. A stalled resume avoids the
    device but is no start failure: the device's count (`failures`) is unchanged."""
    row = connection.execute(
        "SELECT f.device_id FROM hub.session s JOIN hub.session f ON f.id = s.recovery_of"
        " WHERE s.id = %(session)s AND f.device_id IS NOT NULL"
        " AND ((f.first_working_at IS NULL AND (s.recovery_cause = ANY(%(start_causes)s)"
        " OR (s.recovery_cause = ANY(%(access_causes)s) AND "
        + DEVICE_ACCESS.format(session="f")
        + f"))) OR {STALLED_RESUME})",
        {
            "session": session_id,
            "start_causes": list(START_CAUSES),
            "access_causes": list(ACCESS_CAUSES),
            "device_refusals": list(DEVICE_REFUSALS),
            "refused_for": RUNNER_REFUSED_TIME,
        },
    ).fetchone()
    return str(row[0]) if row is not None else avoided_child(connection, session_id)


AVOIDED_CHILD_SQL = (
    "SELECT f.device_id::text FROM hub.session s JOIN hub.session f"
    " ON (f.id = s.retry_of OR f.retry_of = s.retry_of) AND f.id <> s.id AND f.created_at <= s.created_at"
    " WHERE s.id = %s AND s.retry_of IS NOT NULL AND f.device_id IS NOT NULL"
    " ORDER BY f.created_at DESC, f.id DESC LIMIT 1"
)
"""The device of the newest earlier child in the chain of the attempt `s` (`agent_hub.sessions.child_retry`)."""


def avoided_child(connection: Connection, session_id: UUID | str) -> str | None:
    """The device a child's attempt avoids: the one that refused the child before it, or never gave it a VM (ADR-2928);
    None for every other session."""
    row = connection.execute(AVOIDED_CHILD_SQL, (session_id,)).fetchone()
    return None if row is None else str(row[0])


def device_access(connection: Connection, session_id: UUID | str) -> bool:
    """The session's start got no model access because of its device (`DEVICE_ACCESS`): its newest access decision on
    its device named none, held no eligible subscription and excluded one as `runner_refused` for a reason of the
    device - not one that is blocked or used up as well, which is logged as that. The platform's attempt after such a
    failure (`agent_hub.sessions.recovery`) avoids the device while another one is eligible (`avoided`)."""
    row = connection.execute(
        "SELECT 1 FROM hub.session s WHERE s.id = %(session)s AND s.device_id IS NOT NULL AND "
        + DEVICE_ACCESS.format(session="s"),
        {"session": session_id, "device_refusals": list(DEVICE_REFUSALS), "refused_for": RUNNER_REFUSED_TIME},
    ).fetchone()
    return row is not None
