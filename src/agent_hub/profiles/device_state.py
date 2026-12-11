"""The section `agent_profiles` of `GET /v1/device/state` (ADR-094 section 3; extension point
`<area>/device_state.py:SECTION`).

`{"api": 1, "sessions": {session_id: profile|null}, "workgroups": {wg_id: {name: profile}}}` with `profile` =
`{name, operations, reads}`:
- `sessions`: the effective profile of every session placed on the device that has not ended, in a workgroup the device
  is assigned to (`agent_hub.profiles.store.effective`: the task's and every snapshot along the chain of parents; null
  = every right). The runner checks every request, work VM and browser call and read of the session against it.
- `workgroups`: for each assigned workgroup, what every usable profile name resolves to (built-in roles, the
  organization's and the workgroup's own), so the runner can check the profile of a `subagent.request` before it
  registers it (the hub decides bindingly, H2b).

`for_device` (ADR-912): a device that has not announced `orchestrator.lookups` knows neither the lookups nor the right
`browser.input`. It gets the built-in `orchestrator` without its read-only lookups - the profile it knows, by which its
older runner still finds the hosted orchestrator (the name and no operation type) - and every profile with
`browser.open` but without `browser.input` without `browser.open`: its runner maps every browser tool to
`browser.open` and could not keep such a session from acting in a page, so it gets no browser (fail closed). Profiles
with both entries, which the migration gave every profile that had the browser, reach it unchanged.

The section's presence tells a runner that this hub knows profiles; a runner without it (an older hub) knows none.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.features import ORCHESTRATOR_LOOKUPS, announced
from agent_hub.device.state import Section, StateRequest
from agent_hub.profiles import store
from agent_hub.profiles.model import BROWSER_INPUT, BROWSER_OPEN, ORCHESTRATOR, ORCHESTRATOR_OPERATIONS, Profile

API = 1


def for_device(profile: Profile, lookups: bool) -> Profile:
    """`profile` as a device gets it (module docstring): for a device that does not know the right `browser.input`,
    without the orchestrator's lookups and without `browser.open` where the profile lacks the right - such a runner
    maps every browser tool to `browser.open`, so it would let that profile act in a page."""
    if lookups:
        return profile
    operations = profile.operations
    if profile.name == ORCHESTRATOR:
        operations = operations - ORCHESTRATOR_OPERATIONS
    if BROWSER_INPUT not in operations:
        operations = operations - {BROWSER_OPEN}
    return Profile(profile.name, operations, profile.reads)


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The field `agent_profiles` for the device of `request` (module docstring)."""
    lookups = announced(request.connection, request.device_id, ORCHESTRATOR_LOOKUPS)
    wgs = [wg for _org, wg in request.view.assigned()]
    rows = request.connection.execute(
        "SELECT id FROM hub.session WHERE device_id = %s AND state NOT IN ('stopped', 'failed')"
        " AND wg_id = ANY(%s::uuid[]) ORDER BY created_at, id",
        (request.device_id, wgs),
    ).fetchall()
    sessions: dict[str, Any] = {}
    for (session_id,) in rows:
        found = store.effective(request.connection, session_id)
        sessions[str(session_id)] = None if found is None else for_device(found, lookups).as_json()
    workgroups = {
        wg: {
            name: for_device(item.profile, lookups).as_json()
            for name, item in sorted(store.definitions(request.connection, org, wg).items())
        }
        for org, wg in request.view.assigned()
    }
    return {"agent_profiles": {"api": API, "sessions": sessions, "workgroups": workgroups}}


SECTION = Section(("agent_profiles",), provide)
