"""The hub's decisions of the run's devices (ADR-820, work package WP-00): what the runner used to take from its own
environment (pool size, idle times, VM size, work VM pool, browser idle) the run now sets at the hub.

A device decides nothing (rule E-76): every such value comes in the field `decisions` of the device state. The run
writes it with the hub's own `agent_hub.device.decisions.write` - the write behind `PUT /v1/platform/decisions` and
`PUT /v1/orgs/{org}/devices/{device}/operator-root`, with the same check of the value's form and the same history of
`hub.device_decision` -, run with the hub's Python and its writer connection (`WRITE`). The run has no platform
operator's browser session, so it writes beside the route, not through it, and no audit row `device.decision` is
written (the E2E run is test mode; `agent_hub.device.decisions` stays the only writer of the table).

- `platform(ctx, values)`: the platform defaults of the run, once after the migration (`pool.session` from
  `E2E_POOL_SIZE`, `vm_size.cpus` from `E2E_VM_MEMORY_MIB`).
- `Runner.decisions` holds the device overrides a route asked for (`pool.session`, `idle.session_s`, `idle.vm_s`,
  `pool.workvm`, `idle.browser_s`); `override(ctx, runner, changes)` changes them (None withdraws one) and writes them
  at once when the runner is enrolled, else at its enrollment (`enrolled`).
- `restart(runner)`: stop, forget the values the runner keeps in its home (`decisions.json`) and start again, so the
  daemon takes the hub's new values as its first ones instead of restarting itself once more for them
  (`agent_runner.decisions.reconcile`).
"""

from __future__ import annotations

import json
from typing import Any

from orchestrator.context import Context
from orchestrator.services import Runner, ServiceError

MARK = "# e2e: hub decisions (ADR-820)"
WRITE = f"""{MARK}
import json, os, sys
from datetime import UTC, datetime
from uuid import UUID
import psycopg
from agent_hub.device import decisions
values, device = json.loads(sys.argv[1]), sys.argv[2] or None
with psycopg.connect(os.environ["AGENT_HUB_DATABASE"]) as conn, conn.transaction():
    for field, value in values.items():
        decisions.write(conn, field, value, now=datetime.now(UTC), device_id=None if device is None else UUID(device))
"""
FILE = "decisions.json"
DEVICE_FILE = "device.json"
MIB_PER_CPU = 2048
MAX_CPUS = 16
TIMEOUT_S = 60.0


def cpus_of(memory_mib: int) -> int:
    """The cores of the run's session VMs for `E2E_VM_MEMORY_MIB` (2 GiB per core); `build_config` admits only the
    memory of a size every class offers, so the hub takes it and names `vm_size` (`ValueError` for anything else)."""
    if memory_mib % MIB_PER_CPU or not 1 <= memory_mib // MIB_PER_CPU <= MAX_CPUS:
        raise ValueError(f"{memory_mib} MiB is no size of 2 GiB per core")
    return memory_mib // MIB_PER_CPU


def _write(ctx: Context, values: dict[str, Any], device: str | None) -> None:
    hub = ctx.hub
    if hub is None:
        raise ServiceError("no hub to write the decisions to")
    if not values:
        return
    done = hub.node.run(
        [hub.python, "-c", WRITE, json.dumps(values, sort_keys=True), device or ""], env=hub.env, timeout=TIMEOUT_S
    )
    if done["rc"] != 0:
        raise ServiceError(f"decisions not written: {(done['stdout'] + done['stderr']).strip()[-300:]}")


def platform(ctx: Context, values: dict[str, Any]) -> None:
    """The platform defaults of the run (module docstring)."""
    _write(ctx, values, None)


def device_of(runner: Runner) -> str | None:
    """The device ID of an enrolled runner (`device.json` in its home), None before its enrollment."""
    home = runner.env.get("AGENT_RUNNER_HOME", "")
    done = runner.node.run(["cat", f"{home}/{DEVICE_FILE}"]) if home else {"rc": 1, "stdout": ""}
    if done["rc"] != 0:
        return None
    try:
        found = json.loads(str(done["stdout"])).get("device_id")
    except (ValueError, AttributeError):
        return None
    return found if isinstance(found, str) and found else None


def override(ctx: Context, runner: Runner, changes: dict[str, Any]) -> bool:
    """Set the device overrides `changes` of `runner` (None withdraws one); whether any changed. An enrolled runner's
    hub row is written at once, the others at their enrollment."""
    changed = {key: value for key, value in changes.items() if runner.decisions.get(key) != value}
    for key, value in changed.items():
        if value is None:
            runner.decisions.pop(key, None)
        else:
            runner.decisions[key] = value
    if changed:
        device = device_of(runner)
        if device is not None:
            _write(ctx, changed, device)
        if not runner.node.alive(runner.name):
            forget(runner)  # a stopped runner starts with the hub's new values
    return bool(changed)


def enrolled(ctx: Context, runner: Runner) -> None:
    """After an enrollment: the overrides the routes set before it."""
    device = device_of(runner) if runner.decisions else None
    if device is not None:
        _write(ctx, dict(runner.decisions), device)


def forget(runner: Runner) -> None:
    """Remove the values the stopped runner keeps in its home (module docstring)."""
    home = runner.env.get("AGENT_RUNNER_HOME", "")
    if home:
        runner.node.run(["rm", "-f", f"{home}/{FILE}"])


def restart(runner: Runner) -> None:
    """Stop (when running), forget the kept values and start `runner`."""
    if runner.state() != "stopped":
        runner.stop()
    forget(runner)
    runner.start()
