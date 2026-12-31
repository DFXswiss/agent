"""The field `vm_held_warn_s` of the device state's `decisions` (rule E-76, ADR-820; `<area>/decisions.py:FIELDS`,
`agent_hub.device.decisions.compose`): after how many seconds a hold of a stopped outdated VM is worth a look, the figure
the hub itself judges by (`agent_hub.vmswitch.held.HELD_SECONDS`), the same for every device. `agent-runner doctor`
judges by it and has no figure of its own; nothing on the device acts on it. No statement."""

from __future__ import annotations

from agent_hub.device.decisions import DecisionRequest
from agent_hub.vmswitch import held

FIELD = "vm_held_warn_s"


def provide(_request: DecisionRequest) -> object:
    """`vm_held_warn_s` (module docstring)."""
    return held.HELD_SECONDS


FIELDS = {FIELD: provide}
