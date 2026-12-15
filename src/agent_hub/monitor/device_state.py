"""The section `monitor` of `GET /v1/device/state` (ADR-940 sections 3 and 4; extension point
`<area>/device_state.py:SECTION`).

`{"api": 1, "runs": [...], "wakes": [...]}` for the device of the request:

- `runs`: every run the hub ordered for this device and that it has not reported, oldest first:
  `{task_id, run_id, session_id, check_version, timeout_s, ordered_at, last_ok_run_id, last_ok_at}`. The device runs
  the check of that version in the session's VM with the state of the task's newest successful run (`last_ok_run_id`,
  whose sealed state it reads; `last_ok_at` the hub's time of its report, the run's input) and reports it
  (`PUT /v1/device/tasks/{task}/monitor/runs/{run}`).
- `wakes`: every wake not yet delivered of a task whose newest live main session is on this device, oldest first:
  `{task_id, wake_id, run_id, kind, new, changed, cleared}`. The device hands the session the platform prompt of the
  run's hits and reports it delivered (`PUT /v1/device/tasks/{task}/monitor/wakes/{wake}`).
- `notices` (P3): for every owner whose hosted orchestrator's newest main session is live on this device, the newest
  undelivered notice of each of the owner's tasks, oldest first: `{notice_id, task_id, task_number, event,
  session_id}` (`agent_hub.monitorops.notices`). The device hands a session its notices as one platform prompt
  naming each task's number and event and reports them with one report (`PUT /v1/device/monitor/notices/{notice}`).
- `turns` (P3): the turns whose end the device is to report, oldest first, each only while the main session its
  prompt went to is live on this device: `{task_id, kind, ref}` - a delivered wake (`kind` `wake`, `ref` the wake) or
  the newest prompt of the owner's hosted orchestrator (`asked`, `ref` the prompt) whose turn end is not told yet (the
  monitor's sweep closes the watch of a session that ended, `notices.close_ended`). The device
  reports the end of exactly the turn that prompt started (`PUT /v1/device/tasks/{task}/monitor/turns/{ref}`,
  `agent_hub.monitorops.notices.watched`).

Runs and wakes are listed only for tasks of workgroups the device is assigned to, whose mode is on and that are not
closed. A device whose runner is below the minimum runner version (KONZEPT E-89) gets no wake or notice - new work -
and the hub orders no new run for it (`agent_hub.monitor.store`); a run ordered for it before is handed work and stays
listed, as do its `turns`. The failover sweep continues a resting monitor session elsewhere
(`agent_hub.failover.outdated`). The section's presence tells a runner that this hub knows monitors.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.device import runner_version
from agent_hub.device.state import Section, StateRequest
from agent_hub.monitor.store import ACTIVE, LIVE_SESSION
from agent_hub.monitorops import notices

API = 1


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The field `monitor` for the device of `request` (module docstring)."""
    wgs = [wg for _org, wg in request.view.assigned()]
    # KONZEPT E-89: a device below the minimum runner version gets no wake and no notice (new work); a run already
    # ordered for it was handed before (`agent_hub.monitor.store` orders no new one there) and stays listed, as do the
    # turns it reports
    below = runner_version.device_below(request.connection, request.device_id)
    given = [] if below else wgs
    runs = request.connection.execute(
        "SELECT r.task_id, r.id, r.session_id, r.check_version, r.timeout_s, r.ordered_at, ok.id, m.last_ok_at"
        " FROM hub.monitor_run r JOIN hub.task t ON t.id = r.task_id JOIN hub.monitor m ON m.task_id = r.task_id"
        " LEFT JOIN LATERAL (SELECT o.id FROM hub.monitor_run o WHERE o.task_id = r.task_id AND o.state = 'ok'"
        " ORDER BY o.ended_at DESC, o.id DESC LIMIT 1) ok ON true WHERE r.device_id = %s AND r.state = 'ordered'"
        f" AND t.wg_id = ANY(%s::uuid[]) AND {ACTIVE} ORDER BY r.ordered_at, r.id",
        (request.device_id, wgs),
    ).fetchall()
    wakes = request.connection.execute(
        "SELECT w.task_id, w.id, w.run_id, w.kind, w.new_hits, w.changed_hits, w.cleared_hits FROM hub.monitor_wake w"
        " JOIN hub.task t ON t.id = w.task_id WHERE w.delivered_at IS NULL AND w.cancelled_at IS NULL"
        f" AND t.wg_id = ANY(%s::uuid[]) AND {ACTIVE}"
        " AND (SELECT s.device_id FROM hub.session s WHERE s.task_id = w.task_id AND s.depth = 0"
        " AND s.device_id IS NOT NULL AND s.state = ANY(%s) ORDER BY s.created_at DESC, s.id DESC LIMIT 1) = %s"
        " ORDER BY w.ordered_at, w.id",
        (given, list(LIVE_SESSION), request.device_id),
    ).fetchall()
    return {
        "monitor": {
            "api": API,
            "runs": [
                {
                    "task_id": str(task),
                    "run_id": str(run),
                    "session_id": str(session),
                    "check_version": version,
                    "timeout_s": timeout,
                    "ordered_at": format_time(ordered),
                    "last_ok_run_id": None if last_ok is None else str(last_ok),
                    "last_ok_at": None if last_ok_at is None else format_time(last_ok_at),
                }
                for task, run, session, version, timeout, ordered, last_ok, last_ok_at in runs
            ],
            "wakes": [
                {
                    "task_id": str(task),
                    "wake_id": str(wake),
                    "run_id": None if run is None else str(run),
                    "kind": kind,
                    "new": new,
                    "changed": changed,
                    "cleared": cleared,
                }
                for task, wake, run, kind, new, changed, cleared in wakes
            ],
            "notices": [] if below else notices.listed(request.connection, request.device_id),
            "turns": notices.watched(request.connection, request.device_id, wgs, list(LIVE_SESSION)),
        }
    }


SECTION = Section(("monitor",), provide)
