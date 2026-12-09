"""The sections `limits` and `remote_children` of `GET /v1/device/state` (ADR-088 section 2, ADR-631 section 7;
extension point `<area>/device_state.py:SECTION`).

- `limits`: `{"api": 1, "subagent_max_depth", "subagent_max_running", "subagent_max_total",
  "subagent_max_runtime_seconds"}` - the subagent limits of this hub (`AGENT_HUB_SUBAGENT_*`, 0 = no limit). It is the
  one source of the runner: its pre-check of `subagent.request`, the runtime end of children, `get_context.limits` and
  the harness context. A runner that gets no section (an older hub) does no local pre-check and shows the limits as
  unknown.
- `remote_children`: the children of the device's sessions that the hub placed on another device
  (`agent_hub.operations.remote.listing`): not ended or ended within the last hour, with their state, the
  instructions their device accepted (`accepted`; never the `subagent.request` the child was placed with) and those it
  refused (`refused`, each with its code), both only while their operation is `accepted` or `executing`, oldest first,
  at most `LIST_MAX` each. Empty while no child runs elsewhere (always, with `AGENT_HUB_CAPACITY_MOVE` off).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import Section, StateRequest
from agent_hub.operations import remote

API = 1


def provide(request: StateRequest) -> Mapping[str, Any]:
    return {
        "limits": {"api": API, **request.config.subagent_limits.published()},
        "remote_children": remote.listing(request.connection, request.device_id, request.now),
    }


SECTION = Section(("limits", "remote_children"), provide)
