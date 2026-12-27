"""The section `task_modes` of `GET /v1/device/state` (ADR-098 sections 3 and 4; extension point
`<area>/device_state.py:SECTION`).

`{"api": 1, "tasks": {task_id: [{mode, version, chosen_by, way, changed_at, driver, turns}]}}`: the modes that are on
for every task with a session placed on the device that has not ended, in a workgroup the device is assigned to, each
with the driver state last reported (`driver`, null before the first report, and always null for a mode without a
device driver, whose state the hub keeps for itself, `catalog.driven`) and the turn rules of a mode whose next turn the
hub gives (`turns`, `agent_hub.coordinator.turns`; null for every other mode, and for a task in the mode
`coordinator` while no job of the hub continues it: the machine drives no open pull request with a change for it,
`store.normal_turns`). The runner gives the session the brief of each mode and runs its drivers; a device that takes a
task over goes on from the reported state (ADR-087). A task without a mode is not listed. The section's presence tells
a runner that this hub knows modes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.coordinator import store, turns
from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.device.state import Section, StateRequest
from agent_hub.modes import catalog
from agent_hub.modes import store as modes

API = 1
DEVICE_WAY = {modes.HUB_WAY: modes.INHERITED}
"""The way a device gets for one it does not know: a runner refuses the whole section for an unknown way
(`agent_runner.modes.state.WAYS`), and none decides anything by it. A mode the hub switched on itself therefore reads
`inherited` there; the record and the audit keep `hub`."""


MODES = (
    "SELECT m.task_id, m.mode, m.version, m.chosen_by, m.way, m.changed_at, m.driver_state,"
    # what the machine drives (ADR-1417 addendum "An early stop no job continues"): only for the mode coordinator
    " CASE WHEN m.mode = %s THEN " + store.normal_turns("m.task_id") + " ELSE false END"
    " FROM hub.task_mode m"
    " WHERE m.state = 'on' AND m.task_id IN (SELECT s.task_id FROM hub.session s WHERE s.device_id = %s"
    " AND s.state NOT IN ('stopped', 'failed') AND s.wg_id = ANY(%s::uuid[])) ORDER BY m.task_id, m.mode"
)
"""The modes that are on for the tasks of the device's sessions, each with whether a task in the mode `coordinator`
gets the turn rules of a task without the mode (`coordinator.store.normal_turns`, `turns.of`)."""


def _read(request: StateRequest) -> kept.Read:
    """The read of the modes (`MODES`)."""
    return kept.Read(MODES, (turns.MODE, request.device_id, [wg for _org, wg in request.view.assigned()]))


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The field `task_modes` for the device of `request` (module docstring)."""
    rows = kept.rows(request.connection, _read(request))
    tasks: dict[str, list[dict[str, Any]]] = {}
    for task_id, mode, version, chosen_by, way, changed_at, driver, normal in rows:
        tasks.setdefault(str(task_id), []).append(
            {
                "mode": mode,
                "version": version,
                "chosen_by": str(chosen_by),
                "way": DEVICE_WAY.get(way, way),
                "changed_at": format_time(changed_at),
                # a mode the hub runs itself keeps its state at the hub (ADR-1417): the device gets none
                "driver": driver if catalog.driven(mode) else None,
                # the turn rules of a mode whose next turn the hub gives (ADR-1417 addendum of 2026-12-21), none for a
                # task no job of the hub continues (addendum "An early stop no job continues")
                "turns": turns.of(mode, normal=bool(normal)),
            }
        )
    return {"task_modes": {"api": API, "tasks": tasks}}


SECTION = Section(("task_modes",), provide, lambda r: (_read(r),))
