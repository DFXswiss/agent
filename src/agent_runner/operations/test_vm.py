"""What the runner says to the hub of the VM of a `test.run` it carries out itself (ADR-4759; rule E-106).

The hub sees the attempt of a placed run in its own rows, but nothing of a run on the device of its session, nor of an
operation that joined the run of another one, wherever that run is. There the runner reports the two facts the state of
the task needs, in the outbox item `operation_transition` with the state `executing` (`field`):

- `waiting`: the operation goes on and its command does not run yet - with the step to `executing`, and again when a
  later attempt of the operation waits for another VM, or the placed run it joined runs no longer;
- `running`: the command of the test runs in its VM now, at the moment it started, or when a runner takes the run up
  again after a restart (`agent_runner.workvm.testrun.TestRuns.runs`).

Only towards a hub that takes the field (`hub_takes`, `limits.api` `HUB_API` or more); an older hub gets the item as
before.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

TYPE = "test.run"
DATA = "test_vm"
WAITING, RUNNING = "waiting", "running"
HUB_API = 25
"""`limits.api` of a hub that takes `test_vm` in an `operation_transition`."""


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `test_vm` in an `operation_transition` (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def field(op_type: str, word: str, desired: Mapping[str, Any] | None) -> dict[str, str]:
    """`test_vm` of a transition to `executing`; empty for another operation type and towards an older hub."""
    return {DATA: word} if op_type == TYPE and hub_takes(desired) else {}
