"""The class of this device (owner decision of 2026-12-14, ADR-1085; `agent_runner.vm_size`).

The hub keeps the class of every device - the class of the chip its runner reports, or the one a platform operator
chose - and names it in the device state (`vm_class`, absent from an older hub, null for a chip no class names: the hub
then places no new VM on the device, and the runner keeps the class it has, `runner.vm_class unknown`, once); the
runner never chooses it (rule E-76). The class decides the size table of every VM the runner creates -
workgroup VMs and their warm pool, work, test, browser, login and CI VMs and the work VM pool - so the daemon reads it
once at its start (`read`, into `Config.vm_class`, `cli.CommandContext.config`) and every area sizes its VMs from it.

The task `vm-class` (`TASK`) compares the class of each device state with the one the daemon runs with. Another class
is written to `FILE` in the home (atomically, 0600) and the daemon restarts itself through its check of itself
(`selfcheck.tasks.ask`, reason `REASON`, bounded like every self-restart), so the new process sizes every new VM with
it; log line `runner.vm_class changed from=<class> to=<class>`. While the bound holds the restart back the task asks
again every `INTERVAL_S`. A device state without a class (an older hub) names `M6`, the packages as sold before the
classes; a malformed class changes nothing (`runner.vm_class invalid`, once). VMs that exist keep their size: a running
workgroup VM of another size keeps its sessions until it is replaced, and the warm pools give back their VMs of another
size (`vm.pool.Pool.purge`, `has_size`).
"""

from __future__ import annotations

import asyncio
import os
import secrets
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from agent_runner import vm_size

FILE = "vm_class"
"""The file in the runner's home that keeps the class the hub last named."""
REASON = "vm_class"
"""The reason of the self-restart for a new class (`selfcheck.check.ASKED_REASONS`)."""
INTERVAL_S = 15.0
"""How often the task looks at the newest device state (the heartbeat's pace)."""


def read(home: Path) -> str:
    """The class kept in the home; `DEFAULT_CLASS` when there is none or it cannot be read (never a crash at start)."""
    try:
        text = (home / FILE).read_text(encoding="ascii").strip()
        return vm_size.vm_class(text)
    except (OSError, UnicodeDecodeError, ValueError):
        return vm_size.DEFAULT_CLASS


def write(home: Path, vm_class: str) -> None:
    """Keep `vm_class` in the home: written to a new file beside it (0600), then moved over the old one."""
    temporary = home / f".{FILE}.{secrets.token_hex(8)}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as out:
            out.write(f"{vm_size.vm_class(vm_class)}\n")
        os.replace(temporary, home / FILE)
    finally:
        temporary.unlink(missing_ok=True)


def named(desired: Mapping[str, Any] | None) -> str | None:
    """The class a device state names (`M6` without one: an older hub); None without a device state yet, for a
    malformed class and for `null` - a device of a chip no class names, on which the hub places no new VM (ADR-1085
    D16): it changes nothing."""
    if desired is None or ("vm_class" in desired and desired["vm_class"] is None):
        return None
    try:
        return vm_size.vm_class(desired.get("vm_class"))
    except ValueError:
        return None


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.vm_class {text}\n")
    context.log.flush()


async def run(
    context: Any,
    service_of: Callable[[Any], Any] | None = None,
    ask: Callable[[Any, str, float], Any] | None = None,
) -> None:
    """The task `vm-class` (module docstring)."""
    if service_of is None:
        from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the session area builds the service

        service_of = running_service
    if ask is None:
        from agent_runner.selfcheck import tasks as selfcheck_tasks  # noqa: PLC0415 - the check imports the areas

        ask = selfcheck_tasks.ask
    current = context.config.vm_class
    warned = False
    while not context.stopping.is_set():
        service = service_of(context)
        desired = None if service is None else service.env.desired
        found = named(desired)
        if desired is not None and found is None and not warned:
            warned = True
            _line(context, "unknown" if desired.get("vm_class", "") is None else "invalid")
        if found is not None and found != current:
            if await asyncio.to_thread(read, context.config.home) != found:
                await asyncio.to_thread(write, context.config.home, found)
                _line(context, f"changed from={current} to={found}")
            if await ask(context, REASON, 0.0):
                return
        await context.host.sleep(INTERVAL_S)
