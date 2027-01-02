"""Daemon tasks of the VM area (docs/platform/spec/05-runner.md section 1.1, ADR-027 section 4).

| Task | Loop |
|---|---|
| `vm-pool` | reconciliation (once), on-demand, refill, missing, golden switch, clean-up, test VMs, replace, rebuild |
| `vm-idle` | health probe of the running VMs every 5 s, idle stop every 60 s (after the reconciliation) |
| `vm-goldens` | report of the golden images to the hub when they change (`vm.golden_report`) |

`vm-pool` runs its steps after every assignment and every 60 s; the clean-up (`vm.golden_cleanup`) at most every 10 min.
Before the golden switch it finds the stopped workgroup VMs whose Lima instance is gone (`VmManager.missing_pass`).
Its last steps delete the VMs of finished test tasks (ADR-112), carry out the operators' `agent-runner vm replace`
requests and make the fresh VM of every workgroup VM whose instance was found missing and whose sessions wait to
continue (HOT-38).

Both tasks share one `VmManager` per daemon context: `manager_for(context)` builds it on first use from the
configuration (`limactl` from `PATH`, the daemon's store pool, `$AGENT_RUNNER_HOME/vm/` for the tokens) and keeps it
on the context, so the session start (RUN-04) calls `manager_for(context).ensure_vm(...)` on the same instance; the
manager gets the retire hooks of `vm.extensions` bound to the context (KOR-33). On an own device (identity kind `org`)
it gets `vm.on_demand`: no golden and no pool VM until a VM session needs one; the first step of `vm-pool` removes the
pool VMs and goldens of such a device that nobody asked for, and a missing golden starts `agent-runner image build`
in the background (`start_build`). While a valid central certificate names this installation (`central.role.current`,
ADR-538 section 1) it keeps no pool VM (`VmEnv.pool_size`), nor while the hub's newest device state names no warm
reserve VMs (`warm_pool`, the switch `warm_vm_pool`, ADR-1824; `warm_pool_of`).
Every VM state change becomes an outbox item `vm_state` (RUN-02 `runtime(context).enqueue`, then the pusher is
woken) and brings the next heartbeat forward (`WsClient.beat_soon`: the capacity, e.g. `pool_ready`, changed); a
device that is not enrolled has no outbox, its `vm_state` items are written as fact lines to the log. Once the daemon
is stopping (`context.stopping`, set on SIGTERM before the shutdown hooks run) no pool or hot-path clone is started
(decisions KOR-03).
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, cast

from agent_runner import admission, registry
from agent_runner.central import role
from agent_runner.errors import RunnerError
from agent_runner.failplace import PassAlarm, guarded
from agent_runner.host import cli_program
from agent_runner.metrics.device import lima_home
from agent_runner.registry import TaskSpec
from agent_runner.subagents.guest_features import GUEST_HUB_LINK, current_guest
from agent_runner.sync.http import HubTransportError
from agent_runner.sync.runtime import runtime
from agent_runner.vm import device_class, golden_report, lima, records, room
from agent_runner.vm.capacity import (
    NO_USAGE,
    Usage,
    allocated_bytes,
    disk_free_mib,
    fresh_used_mib,
    measured_used_mib,
    physical_memory_mib,
)
from agent_runner.vm.extensions import Retire, retire_hooks
from agent_runner.vm.guest_hub import SessionLinks
from agent_runner.vm.hostload import HostLoad
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.on_demand import OnDemand
from agent_runner.vm.pool import VmEnv, VmSettings, warm_pool_named, warm_pool_unreadable
from agent_runner.vm.records import TokenStore

POOL_INTERVAL_S = 60.0
HEALTH_INTERVAL_S = 5.0
IDLE_INTERVAL_S = 60.0
MANAGER_KEY = "_vm_manager"


def _line(context: Any, name: str, fields: dict[str, str | int]) -> None:
    text = " ".join(f"{key}={value}" for key, value in fields.items())
    context.log.write(f"runner.{name}{' ' if text else ''}{text}\n")
    context.log.flush()


def usage_of(context: Any, providers: list[Any]) -> Any:
    """The sum of the other areas' `USAGE` (ADR-075 section 2) for this daemon context."""

    async def other_usage() -> Usage:
        total = NO_USAGE
        for provide in providers:
            found = await provide(context)
            if not isinstance(found, Usage):
                raise RunnerError("registry_invalid", "capacity")
            total = total + found
        return total

    return other_usage


def reclaim_of(context: Any, providers: list[Any]) -> Any:
    """Ask the other areas' `RECLAIM` in turn to give back `need_mib` for a workgroup VM (ADR-059 addendum 4)."""

    async def reclaim(need_mib: int) -> int:
        released = 0
        for give in providers:
            if released < need_mib:
                released += int(await give(context, need_mib - released))
        return released

    return reclaim


def figures_of(context: Any, providers: list[Any]) -> Any:
    """The other areas' `FIGURES` (`registry.capacity_figures`) for this daemon context, merged in area order."""

    async def figures() -> dict[str, int]:
        found: dict[str, int] = {}
        for provide in providers:
            found.update(await provide(context))
        return found

    return figures


def warm_pool_of(context: Any) -> bool | None:
    """The hub's `warm_pool` of the newest device state of this daemon (`vm.pool.warm_pool_named`, ADR-1824): None
    while there is none yet."""
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the session area builds the service

    service = running_service(context)
    return warm_pool_named(None if service is None else service.env.desired)


def warm_pool_unreadable_of(context: Any) -> bool:
    """Whether the newest device state of this daemon names `warm_pool` with a value that is no boolean
    (`vm.pool.warm_pool_unreadable`, ADR-1824)."""
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the session area builds the service

    service = running_service(context)
    return warm_pool_unreadable(None if service is None else service.env.desired)


def build_manager(context: Any) -> VmManager:
    config = context.config
    log = functools.partial(_line, context)
    home = lima_home(context.host.env)

    async def sink(body: dict[str, Any]) -> None:
        sync = runtime(context)
        if sync is None:
            # Not enrolled: there is no outbox to write to.
            _line(context, "vm.state", {"body": json.dumps(body, sort_keys=True, separators=(",", ":"))})
            return
        async with context.pool.connection() as conn, conn.transaction():
            await sync.enqueue(conn, "vm_state", body)
        sync.pusher.notify()
        sync.ws.beat_soon()

    # the central executor's Linux host runs no VM at all (`Config.container_host`): its Lima answers every call as
    # missing and it keeps no warm VM, whatever a central certificate says (ADR-538 sections 1 and 2)
    free = vm_free(context)
    limactl = lima.refused_limactl if free else functools.partial(lima.run_limactl, env=dict(context.host.env))
    central = (lambda: True) if free else functools.partial(role.current, context)
    env = VmEnv(
        lima=lima.Lima(limactl, prefix=config.vm_prefix),
        db=context.pool,
        settings=VmSettings.from_config(config),
        tokens=TokenStore(config.home / "vm"),
        physical_mib=physical_memory_mib,
        sink=sink,
        log=log,
        sleep=context.host.sleep,
        clock=context.host.clock,
        stopping=context.stopping.is_set,
        other_usage=usage_of(context, registry.capacity_usages()),
        reclaim=reclaim_of(context, registry.capacity_reclaimers()),
        figures=figures_of(context, registry.capacity_figures()),
        admission=admission.of(context),
        cpus=os.cpu_count,
        disk_free_mib=functools.partial(disk_free_mib, home),
        measured_used_mib=measured_used_mib,
        measured_now_mib=fresh_used_mib,
        host_load=HostLoad().measure,
        golden_records=config.home / "golden",
        central=central,
        warm_pool=functools.partial(warm_pool_of, context),
        warm_pool_unreadable=functools.partial(warm_pool_unreadable_of, context),
        allocated_of=lambda name: allocated_bytes(Path(home) / name),
    )
    env.session_room = room.checker(
        env,
        load_max=config.vm_load_max_percent / 100,
        tasks_of=lambda row: records.session_tasks(env.db, row.id),
        disk_min_mib=config.vm_disk_free_min_mib,
    )
    env.desired = functools.partial(desired_of, context)
    env.guest_links = SessionLinks(
        request=functools.partial(hub_request, context),
        desired=env.desired,
        holds_change=functools.partial(current_guest, env.db, version=GUEST_HUB_LINK),
        now=env.now,
        log=log,
        sleep=context.host.sleep,
    )
    manager = VmManager(env, retire=Retire(context, retire_hooks(), log))
    identity = getattr(context, "identity", None)
    if getattr(getattr(identity, "device", None), "kind", None) == "org":
        # an own device: no golden and no pool VM until a VM session needs one (`vm.on_demand`, HOT-50 rule)
        manager.on_demand = OnDemand(env, config.home, build=functools.partial(start_build, context))
    return manager


def desired_of(context: Any) -> Mapping[str, Any] | None:
    """The device state of the last reconcile (`SessionEnv.desired`), None before the first one (no session service
    yet): the hub's order of the running VMs of a workgroup comes from it (`session_vm_order`, ADR-1872)."""
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the session service imports the VM area

    service = running_service(context)
    return None if service is None else service.env.desired


async def hub_request(context: Any, method: str, target: str, body: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """One signed request of the device to the hub (`HubClient.request`) for the session VMs' own links
    (`vm.guest_hub`); a device that is not enrolled has no hub client (`not_enrolled`)."""
    sync = runtime(context)
    if sync is None:
        raise HubTransportError("not_enrolled")
    answer: Mapping[str, Any] = await sync.client.request(method, target, None if body is None else dict(body))
    return answer


def start_build(context: Any) -> subprocess.Popen[bytes]:
    """`agent-runner image build` of this installation in the background, with the daemon's settings; its output goes
    to the image log (`<home>/log/image.log`, written by the command itself)."""
    return subprocess.Popen(
        [*cli_program(), "image", "build", "--json"],
        env=dict(context.host.env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def manager_for(context: Any) -> VmManager:
    """The VM manager of this daemon context (built once)."""
    state = vars(context)
    manager = state.get(MANAGER_KEY)
    if manager is None:
        manager = build_manager(context)
        state[MANAGER_KEY] = manager
    return cast(VmManager, manager)


ALARM_KEY = "_vm_pass_alarm"


def _pass(context: Any) -> Callable[[str, Awaitable[object]], Awaitable[bool]]:
    """Runs one pass guarded (`failplace.guarded`, HOT-59): a failure is logged with its place, the round goes on and
    the pass's alarm is raised once (`runner.alert pass_failing area=vm`, one `PassAlarm` per daemon context)."""

    def line(text: str) -> None:
        context.log.write(text + "\n")
        context.log.flush()

    alarm = cast(PassAlarm, vars(context).setdefault(ALARM_KEY, PassAlarm(line, "vm")))

    def run(name: str, work: Awaitable[object]) -> Awaitable[bool]:
        return guarded(line, "vm", name, work, alarm=alarm)

    return run


def vm_free(context: Any) -> bool:
    """The central executor's Linux host (`Config.container_host`): no VM pass runs there."""
    return bool(getattr(getattr(context, "config", None), "container_host", False))


async def run_pool(context: Any) -> None:
    if vm_free(context):
        await context.stopping.wait()
        return
    manager = manager_for(context)
    # Once per daemon: after a restart of this task other VM work may be in flight, which a second
    # reconciliation would mistake for crash leftovers.
    if not manager.reconciled:
        await manager.reconcile()
    guard = _pass(context)
    while not context.stopping.is_set():
        if manager.on_demand is not None:
            await guard("on_demand_clean", manager.on_demand.clean_pass())
        await guard("refill", manager.refill())
        await guard("missing_pass", manager.missing_pass())
        await guard("golden_switch", manager.golden_switch.run_pass())
        await guard("golden_cleanup", manager.golden_cleanup.run_pass())
        await guard("dedicated_pass", manager.dedicated_pass())
        await guard("replace_pass", manager.replace_pass())
        await guard("rebuild_pass", manager.rebuild_pass())
        await manager.wait_refill(POOL_INTERVAL_S)


async def run_idle(context: Any) -> None:
    if vm_free(context):
        await context.stopping.wait()
        return
    manager = manager_for(context)
    await manager.wait_reconciled()
    sleep, clock = context.host.sleep, context.host.clock
    last_idle = clock()
    guard = _pass(context)
    while not context.stopping.is_set():
        await guard("health_pass", manager.health_pass())
        if clock() - last_idle >= IDLE_INTERVAL_S:
            last_idle = clock()
            await guard("idle_pass", manager.idle_pass())
        await sleep(HEALTH_INTERVAL_S)


async def run_goldens(context: Any) -> None:
    """The report of the device's golden images to the hub (`vm.golden_report`)."""
    sync = runtime(context)
    if vm_free(context) or sync is None:
        await context.stopping.wait()
        return
    home = lima_home(context.host.env)
    await golden_report.run(
        context, golden_report.Report(context.pool, home, sync, functools.partial(desired_of, context))
    )


TASKS = [
    TaskSpec("vm-pool", run_pool),
    TaskSpec("vm-idle", run_idle),
    TaskSpec("vm-class", device_class.run),
    TaskSpec("vm-goldens", run_goldens),
]
