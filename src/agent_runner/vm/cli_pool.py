"""`agent-runner pool status` (docs/platform/spec/05-runner.md sections 1.2, 3.2, 3.4).

Facts (codes, counts and names of the runner itself; never a token or hash):

    runner.pool.vm vm_id=... lima_name=... golden_version=... created_at=... instance=Running|Stopped|missing
    runner.pool.decisions missing=<field>      (only before the hub's first decisions)
    runner.pool size=<n> ready=<n> golden=<version|none> refill=<state> warm=on|off|unknown|unreadable
    runner.capacity budget_mib=... used_mib=... slots_total=... slots_free=... pool_ready=... capacity_low=yes|no

`size` is the warm VMs the device keeps now: the hub's `decisions.pool.session` (ADR-820) while the hub's switch
`warm_vm_pool` is on, else 0 (ADR-1824); 0 as well while the hub names `pool.session` 0 (an E2E test holds the
pool empty so) or no pool or VM size at all. Before the daemon kept the hub's first decisions the command still answers,
as `doctor status` does: the fact `runner.pool.decisions missing=<field>`, `size=0`, `refill=disabled` and the slots
`unknown`. `warm` is the switch's state the daemon applied last
(`vm.pool.WARM_POOL_KEY` in `runner.sync_state`;
`unknown` before the daemon saw a device state; `unreadable` for a value that is no boolean, kept off). `refill` is
`disabled` (held empty), `off` (the hub's switch is off or unreadable: VMs only on demand), `held` (the switch is
not known yet), `no_golden` (no ready golden), `full` (pool complete), `no_capacity` (no free RAM for one more)
or `pending` (the daemon will add VMs). The command reads the store like `image list` (a stopped cluster is started
for the command) and needs no hub configuration.
"""

from __future__ import annotations

import argparse
from datetime import UTC
from typing import Any

from agent_runner import decisions
from agent_runner.config import Config
from agent_runner.vm import capacity as capacity_module
from agent_runner.vm import cli as image_cli
from agent_runner.vm import golden
from agent_runner.vm.pool import WARM_POOL_KEY, warm_pool_size

EXIT_OK = 0


def register(subparsers: Any) -> None:
    pool = subparsers.add_parser("pool", help="warm pool of VMs")
    actions = pool.add_subparsers(dest="pool_command", metavar="ACTION", required=True)
    status = actions.add_parser("status", help="pool VMs, refill state and capacity")
    status.set_defaults(handler=cmd_status)


def refill_state(size: int, ready: int, golden_version: str | None, fits: bool, warm: str = "on") -> str:
    """The refill state of the module docstring; `size` is the device's pool size (the hub's
    `decisions.pool.session`, 0 without it), `fits` whether the free RAM holds one more pool VM, `warm` the
    recorded state of the hub's switch (ADR-1824)."""
    if size == 0:
        return "disabled"
    if warm != "on":
        return "held" if warm == "unknown" else "off"  # off, or unreadable: no reserve either way
    if golden_version is None:
        return "no_golden"
    if ready >= size:
        return "full"
    return "pending" if fits else "no_capacity"


def cmd_status(_args: argparse.Namespace, ctx: Any) -> int:
    config: Config = ctx.config(require=frozenset())
    with image_cli.existing_store(config, ctx) as dsn:
        if dsn is None:
            rows: list[dict[str, Any]] = []
            slots: list[tuple[str, int]] = []
            ready = None
            warm = "unknown"
        else:
            with golden.connect(dsn) as conn:
                found = conn.execute("SELECT value FROM runner.sync_state WHERE key = %s", (WARM_POOL_KEY,)).fetchone()
                warm = "unknown" if found is None else str(found["value"])
                rows = conn.execute(
                    "SELECT id, lima_name, golden_version, created_at FROM runner.vm WHERE state = 'pool'"
                    " ORDER BY created_at, id"
                ).fetchall()
                slots = [
                    (row["state"], int(row["memory_mib"]))
                    for row in conn.execute("SELECT state, memory_mib FROM runner.vm WHERE state <> 'deleted'")
                ]
                ready = golden.ready_golden(conn)
    instances: dict[str, str] = {}
    if rows:
        instances = {instance.name: instance.status for instance in image_cli.make_lima(config, ctx.host.env).list()}
    for row in rows:
        ctx.out.fact(
            "pool.vm",
            {
                "vm_id": row["id"],
                "lima_name": row["lima_name"],
                "golden_version": row["golden_version"],
                "created_at": row["created_at"].astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "instance": instances.get(row["lima_name"], "missing"),
            },
        )
    try:
        vm_memory_mib: int | None = config.vm_pool_memory_mib
        pool_size = config.pool_size
    except decisions.DecisionMissing as missing:
        # no decision of the hub yet (ADR-820), as `doctor status`: no pool and no slots in a size of the device's own
        ctx.out.fact("pool.decisions", {"missing": missing.field})
        vm_memory_mib, pool_size = None, 0
    capacity = capacity_module.compute(
        physical_mib=capacity_module.physical_memory_mib(),
        reserve_mib=config.memory_reserve_mib,
        vm_memory_mib=0 if vm_memory_mib is None else vm_memory_mib,
        vms=slots,
    )
    version = None if ready is None else ready.version
    fits = capacity.fits(capacity_module.vm_footprint_mib(vm_memory_mib or 0), now=True)
    ctx.out.fact(
        "pool",
        {
            "size": warm_pool_size(pool_size, warm),
            "ready": len(rows),
            "golden": version or "none",
            "refill": refill_state(pool_size, len(rows), version, fits, warm),
            "warm": warm,
        },
    )
    ctx.out.fact(
        "capacity",
        {
            "budget_mib": capacity.budget_mib,
            "used_mib": capacity.used_mib,
            "slots_total": "unknown" if vm_memory_mib is None else capacity.slots_total,
            "slots_free": "unknown" if vm_memory_mib is None else capacity.slots_free,
            "pool_ready": capacity.pool_ready,
            "capacity_low": capacity.capacity_low,
        },
    )
    return EXIT_OK
