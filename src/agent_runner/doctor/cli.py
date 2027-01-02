"""`agent-runner status [--json]` and `agent-runner doctor [--clear NAME]` (05-runner.md section 1.2).

`status` reads the identity files and the runner store (a stopped cluster is started for the command and stopped
afterwards, `vm.cli.existing_store`); it makes no hub request. Facts, one per line (`--json`: one document):

    runner.status.identity enrolled=yes|no [device_id=… kind=org|platform hub_url=… enrolled_at=…]
    runner.status.hub last_connect=<time|never> sync=ok|<sync_fatal code> revoked=no|<reason> stopped_orgs=<n>
        platform_log=ok|<code>
    runner.status.outbox position=known|unknown last_origin_seq=<n> next_origin_seq=<n> pushed_origin_seq=<n>
        backlog=<n>
    runner.status.keys orgs=<verified org logs> scope_keys=<n>
    runner.status.vm vm_id=… lima_name=… state=… wg_id=<id|none> golden_version=…
        cordoned=no|cordon|replace|cordon,replace      (per VM, not deleted; closed for new sessions, `vm cordon`)
    runner.status.session session_id=… state=… wg_id=… vm_id=<id|none> depth=<n>        (per session not ended)
    runner.status.golden version=… guest_version=<v|unknown> state=ready|retired|building|unknown vms=<n>
        supported=yes|no role=current|unused|kept bytes=<n|unknown>       (per golden version, HOT-38)
    runner.status.goldens count=<n> bytes=<n> unused=<n> unused_bytes=<n> min_guest=<v> vms_unsupported=<n>
    runner.status.pool size=<n> ready=<n> warm=on|off|unknown|unreadable    (the hub's pool.session while its switch
        `warm_vm_pool` is on, else 0; ADR-1824, ADR-820)
    runner.capacity budget_mib=… used_mib=… pool_ready=… capacity_low=yes|no
    runner.status.workvm slots=… held=… free=… stopped=… waiting=… oldest_wait_s=… memory_free_mib=…
        load_pct=… load_max_pct=… disk_used_gib=…   (with a store)

The golden facts (`vm.guest_stand.golden_uses`, HOT-38) say how many VMs (not `deleted`, pool VMs included) run each
golden and so each guest stand, whether that guest reaches the runner's minimum (`supported`), the golden's role
(`current`, `unused`: what the clean-up of the daemon removes, `kept`: in use or being built) and the space
its instance takes in the Lima home (allocated blocks; `unknown` for a shared cache or an unreadable directory).
`vms_unsupported` counts the VMs on a guest below `min_guest`.

`doctor` runs the checks of `doctor.checks` and prints `runner.doctor.check name=… result=ok|warn|fail detail=…
[value=…]` per check and `runner.doctor result=ok|warn|fail` last; the exit code is 1 when a check failed. With
`--clear NAME` it removes one operator marker (`sync_fatal`, `platform_stopped`, `org_stopped_<32 hex>`) from the
store instead (`runner.doctor.cleared name=… removed=yes|no`); it takes effect at the next daemon start.
Never printed: keys, tokens, codes, decrypted content.

`last_origin_seq` is the highest number the device assigned: the highest stored item, or the hub position adopted by a
wiped store that has not written an item since (DR-01; the outbox is empty then, KOR-10); `next_origin_seq` is the
number the next item takes (`sync.outbox.enqueue`), after a stop for a missing receipt the one behind the hub's position
then (`sync.outbox.UNPROVEN`). `position=unknown`: the store has not learned the hub's position
yet (fresh or wiped, before the first reconnect); `pushed_origin_seq` is shown as 0 then and the numbers are not final
(the items are renumbered to follow the hub's position when it is adopted).
"""

from __future__ import annotations

import argparse
import functools
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import psycopg

from agent_runner import admission, decisions, service
from agent_runner.config import Config
from agent_runner.doctor import checks, storage
from agent_runner.errors import RunnerError
from agent_runner.metrics.device import lima_home
from agent_runner.sessions.records import FINAL
from agent_runner.store.cluster import store_auth
from agent_runner.vm import capacity as capacity_module
from agent_runner.vm import cli as store_cli
from agent_runner.vm import guest_stand, lima
from agent_runner.vm import records as vm_records
from agent_runner.vm.pool import WARM_POOL_KEY, warm_pool_size
from agent_runner.workvm import accounts, firewall
from agent_runner.workvm.records import SLOT_STATES

EXIT_OK = 0
EXIT_FAILURE = 1
WS_LAST_CONNECT = "hub_ws_last_connect"
PUSHED = "pushed_origin_seq"
UNPROVEN = "outbox_unproven"
PLATFORM_STOPPED = "platform_stopped"


def register(subparsers: Any) -> None:
    status = subparsers.add_parser("status", help="identity, hub connection, outbox, VMs, sessions, pool, capacity")
    status.set_defaults(handler=cmd_status)
    doctor = subparsers.add_parser("doctor", help="check the host, the store, the image and the hub")
    doctor.add_argument("--clear", metavar="NAME", help="remove an operator marker (sync_fatal, platform_stopped, ...)")
    doctor.set_defaults(handler=cmd_doctor)


def default_options() -> checks.DoctorOptions:
    """The options of a real run (tests replace this function)."""
    return checks.DoctorOptions()


WORKVM_SLOTS = (
    "SELECT (SELECT count(*) FROM (SELECT slot FROM runner.workvm WHERE state = ANY(%s) AND remote_placement IS NULL"
    " UNION SELECT slot FROM runner.workvm_pool) AS held),"
    " (SELECT count(*) FROM runner.workvm WHERE state = 'stopped'),"
    " (SELECT count(*) FROM runner.workvm_wait WHERE kind = 'work'),"
    " (SELECT COALESCE(EXTRACT(EPOCH FROM now() - min(since)), 0)::bigint FROM runner.workvm_wait WHERE kind = 'work'),"
    " (SELECT COALESCE(sum(memory_mib), 0) FROM runner.workvm WHERE state = ANY(%s) AND remote_placement IS NULL)"
    " + (SELECT COALESCE(sum(memory_mib), 0) FROM runner.workvm_pool),"
    " (SELECT COALESCE(sum(disk_gib), 0) FROM runner.workvm WHERE state <> 'deleted' AND remote_placement IS NULL)"
    " + (SELECT count(*) FROM runner.workvm_pool) * 50"
)
"""Only the work VMs on this device, never a session's VM the hub placed on another one (`workvm.records.live`). Work
VM slots held (a VM that is not stopped, a pool entry), stopped VMs, waiting requests, the age of the oldest in
seconds, the RAM (MiB) and the disk (GiB) work VMs and their pool hold (ADR-059 addendum 4, `workvm.records`)."""
ADMISSION = (
    "SELECT kind, (CASE kind WHEN 'session' THEN (SELECT count(*) FROM runner.vm WHERE state = ANY(%s))"
    " WHEN 'work' THEN (SELECT count(*) FROM runner.workvm WHERE state = ANY(%s) AND remote_placement IS NULL)"
    " ELSE 0 END),"
    " (SELECT count(*) FROM runner.workvm_wait w WHERE w.kind = k.kind AND (w.until IS NULL OR w.until > now())),"
    " (SELECT COALESCE(EXTRACT(EPOCH FROM now() - min(w.since))::int, 0) FROM runner.workvm_wait w"
    " WHERE w.kind = k.kind AND (w.until IS NULL OR w.until > now()))"
    " FROM unnest(%s::text[]) AS k(kind)"
)
"""Per kind of the device's admission (05-runner.md section 3.8): the active instances (workgroup VMs that hold a slot,
work VMs that are not stopped; CI is not built), the waiting requests and the longest wait in seconds (the mirror
`runner.workvm_wait`; Release 44: the reason and its numbers are in the runner log, `runner.workvm admission_wait`)."""
ACTIVE_VM_STATES = ["assigning", "running", "stopping"]
ACTIVE_WORKVM_STATES = ["starting", "running", "stopping", "deleting"]


def _rows(dsn: str | None, lima: Path) -> dict[str, Any]:
    empty: dict[str, Any] = {
        "state": {},
        "last": 0,
        "backlog": 0,
        "orgs": 0,
        "keys": 0,
        "vms": [],
        "sessions": [],
        "workvm": None,
        "kinds": [],
        "goldens": [],
    }
    if dsn is None:
        return empty
    try:
        with psycopg.connect(dsn) as conn:
            state = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM runner.sync_state")}
            pushed = int(state.get(PUSHED, "0") or 0)
            row = conn.execute(
                "SELECT GREATEST(COALESCE(MAX(origin_seq), 0), %s), COUNT(*) FILTER (WHERE origin_seq > %s)"
                " FROM runner.outbox",
                (pushed, pushed),
            ).fetchone()
            counts = conn.execute(
                "SELECT (SELECT COUNT(*) FROM runner.log_head), (SELECT COUNT(*) FROM runner.scope_key)"
            ).fetchone()
            vms = conn.execute(
                "SELECT v.id, v.lima_name, v.state, v.wg_id::text, v.golden_version, v.memory_mib,"
                " COALESCE(c.why, 'no') FROM runner.vm v LEFT JOIN (" + vm_records.CORDONED + ") AS c"
                " ON c.vm_id = v.id WHERE v.state <> 'deleted' ORDER BY v.created_at, v.id"
            ).fetchall()
            sessions = conn.execute(
                "SELECT id::text, state, wg_id::text, vm_id, depth FROM runner.session WHERE state <> ALL(%s)"
                " ORDER BY created_at, id",
                (sorted(FINAL),),
            ).fetchall()
            states = list(SLOT_STATES)
            slots = conn.execute(WORKVM_SLOTS, (states, states)).fetchone()
            kinds = conn.execute(ADMISSION, (ACTIVE_VM_STATES, ACTIVE_WORKVM_STATES, list(admission.KINDS))).fetchall()
            goldens = guest_stand.golden_uses(conn, lima)
    except psycopg.Error:
        raise RunnerError("store_unavailable") from None
    assert row is not None
    assert counts is not None
    assert slots is not None
    return {
        "state": state,
        "last": int(row[0]),
        "backlog": int(row[1]),
        "orgs": int(counts[0]),
        "keys": int(counts[1]),
        "vms": vms,
        "sessions": sessions,
        "workvm": tuple(int(value) for value in slots),
        "kinds": [(str(kind), int(active), int(waiting), int(waited)) for kind, active, waiting, waited in kinds],
        "goldens": goldens,
    }


def cmd_status(_args: argparse.Namespace, ctx: Any) -> int:
    config: Config = ctx.config(require=frozenset())
    identity = ctx.identity(config)
    with store_cli.existing_store(config, ctx) as dsn:
        found = _rows(dsn, Path(lima_home(ctx.host.env)))
    out = ctx.out
    if identity is None:
        out.fact("status.identity", {"enrolled": False})
    else:
        device = identity.device
        out.fact(
            "status.identity",
            {
                "enrolled": True,
                "device_id": device.device_id,
                "kind": device.kind,
                "hub_url": device.hub_url,
                "enrolled_at": device.enrolled_at,
            },
        )
    state: dict[str, str] = found["state"]
    out.fact(
        "status.hub",
        {
            "last_connect": state.get(WS_LAST_CONNECT, "never"),
            "sync": state.get("sync_fatal", "ok"),
            "revoked": state.get(checks.REVOKED, "no"),
            "removed": state.get(checks.REMOVED, "no"),
            "stopped_orgs": sum(1 for key in state if key.startswith(checks.ORG_STOPPED)),
            "platform_log": state.get(PLATFORM_STOPPED, "ok"),
        },
    )
    out.fact(
        "status.outbox",
        {
            "position": "known" if PUSHED in state else "unknown",
            "last_origin_seq": found["last"],
            "next_origin_seq": max(found["last"], int(state.get(UNPROVEN, "0") or 0)) + 1,
            "pushed_origin_seq": int(state.get(PUSHED, "0") or 0),
            "backlog": found["backlog"],
        },
    )
    out.fact("status.keys", {"orgs": found["orgs"], "scope_keys": found["keys"]})
    for vm_id, name, vm_state, wg, golden, _memory, cordoned in found["vms"]:
        out.fact(
            "status.vm",
            {
                "vm_id": vm_id,
                "lima_name": name,
                "state": vm_state,
                "wg_id": wg or "none",
                "golden_version": golden,
                "cordoned": cordoned,
            },
        )
    for sid, session_state, wg, vm_id, depth in found["sessions"]:
        out.fact(
            "status.session",
            {"session_id": sid, "state": session_state, "wg_id": wg, "vm_id": vm_id or "none", "depth": depth},
        )
    _golden_facts(out, found["goldens"])
    slots = [(str(vm[2]), int(vm[5])) for vm in found["vms"]]
    physical = capacity_module.physical_memory_mib()
    held = capacity_module.SLOT_STATES
    try:
        vm_memory_mib = config.vm_pool_memory_mib
        pool_size = config.pool_size
    except decisions.DecisionMissing as missing:
        # no decision of the hub yet (ADR-820): the device keeps no pool
        out.fact("status.decisions", {"missing": missing.field})
        vm_memory_mib, pool_size = 0, 0
    capacity = capacity_module.compute(
        physical_mib=physical,
        reserve_mib=config.memory_reserve_mib,
        vm_memory_mib=vm_memory_mib,
        vms=slots,
    )
    warm = state.get(WARM_POOL_KEY, "unknown")  # the hub's switch as the daemon applied it last (ADR-1824)
    out.fact("status.pool", {"size": warm_pool_size(pool_size, warm), "ready": capacity.pool_ready, "warm": warm})
    out.fact(
        "capacity",
        {
            "budget_mib": capacity.budget_mib,
            "used_mib": capacity.used_mib,
            "pool_ready": capacity.pool_ready,
            "capacity_low": capacity.capacity_low,
        },
    )
    if found["workvm"] is not None:
        workgroup = sum(capacity_module.vm_footprint_mib(memory) for state, memory in slots if state in held)
        _workvm_fact(out, config, found["workvm"], physical, workgroup)
    for kind, active, waiting, waited in found["kinds"]:  # fewest active first (05-runner.md section 3.8)
        out.fact("status.admission", {"kind": kind, "active": active, "waiting": waiting, "waited_s": waited})
    return EXIT_OK


def _size(value: int | None) -> int | str:
    return "unknown" if value is None else value


def _golden_facts(out: Any, goldens: list[guest_stand.GoldenUse]) -> None:
    """`status.golden` per golden version and the sum `status.goldens` (HOT-38, module docstring)."""
    for use in goldens:
        out.fact(
            "status.golden",
            {
                "version": use.version,
                "guest_version": use.guest_version or "unknown",
                "state": use.state,
                "vms": use.vms,
                "supported": use.supported,
                "role": use.role,
                "bytes": _size(use.bytes),
            },
        )
    known = [use.bytes for use in goldens if use.bytes is not None]
    unused = [use for use in goldens if use.unused]
    out.fact(
        "status.goldens",
        {
            "count": len(goldens),
            "bytes": sum(known),
            "unused": len(unused),
            "unused_bytes": sum(use.bytes or 0 for use in unused),
            "min_guest": guest_stand.MIN_GUEST_TEXT,
            "vms_unsupported": sum(use.vms for use in goldens if not use.supported),
        },
    )


def _workvm_fact(out: Any, config: Config, counts: tuple[int, ...], physical: int, workgroup_mib: int) -> None:
    """`runner.status.workvm`: the slots and what the device's admission sees free (ADR-059 addendum 4, 05 §3.8)."""
    held, stopped, waiting, oldest, work_mib, disk_gib = counts
    total = accounts.slot_count(physical, config.memory_reserve_mib)
    work = work_mib + held * capacity_module.VM_HOST_MIB  # every work VM and pool entry with its host share
    room = physical - capacity_module.host_reserve_mib(config.memory_reserve_mib) - workgroup_mib - work
    out.fact(
        "status.workvm",
        {
            "slots": total,
            "held": held,
            "free": max(0, total - held),
            "stopped": stopped,
            "waiting": waiting,
            "oldest_wait_s": oldest,
            "memory_free_mib": max(0, room),
            # the 1-minute load per core and the bound of the work and CI VM queue (`CPU_LOAD_MAX_PERCENT`); the
            # heartbeat no longer reports them (ADR-819), the device's load score comes from its real CPU and RAM use
            "load_pct": round(capacity_module.cpu_load_per_core() * 100),
            "load_max_pct": round(admission.cpu_load_max(config.cpu_load_max_percent) * 100),
            "disk_used_gib": disk_gib,
        },
    )


def _clear(config: Config, ctx: Any, name: str) -> int:
    if not checks.clearable(name):
        raise RunnerError("marker_invalid")
    with store_cli.existing_store(config, ctx) as dsn:
        if dsn is None:
            raise RunnerError("store_unavailable")
        removed = checks.clear_marker(dsn, name)
    ctx.out.fact("doctor.cleared", {"name": name, "removed": removed})
    return EXIT_OK


def _report(ctx: Any, found: list[checks.Check]) -> int:
    for item in found:
        fields: dict[str, str | int | bool] = {"name": item.name, "result": item.result, "detail": item.detail}
        if item.value is not None:
            fields["value"] = item.value
        ctx.out.fact("doctor.check", fields)
    results = {item.result for item in found}
    overall = checks.FAIL if checks.FAIL in results else checks.WARN if checks.WARN in results else checks.OK
    ctx.out.fact("doctor", {"result": overall})
    return EXIT_FAILURE if overall == checks.FAIL else EXIT_OK


def workvm_slots(config: Config, installed: Callable[[Sequence[tuple[int, str, int]]], bool] | None = None) -> int:
    """The work VM slots of this device for the volume check: as many as the admission admits (`accounts.slot_count`, at
    least 1, no setting, ADR-059 addendum 4) once the slot accounts are installed (`agent-runner workvm install`),
    else 0; in self mode the RAM alone."""
    count = accounts.slot_count(capacity_module.physical_memory_mib(), config.memory_reserve_mib)
    if config.workvm_slots_self:
        return count
    from agent_runner.workvm import service as workvm_service  # noqa: PLC0415 - the daemon's area, only here

    probe = workvm_service.installed if installed is None else installed
    return count if probe(accounts.slot_accounts(config.vm_prefix, count, config.workvm_ssh_port_base)) else 0


def own_work_tag(config: Config) -> str | None:
    """The source tag of the runner's own work image sources (`workvm.image.own_tag`, HOT-60)."""
    from agent_runner.workvm import image as workvm_image  # noqa: PLC0415 - the daemon's area, only here
    from agent_runner.workvm import service as workvm_service  # noqa: PLC0415

    return workvm_image.own_tag(config.workvm_template or workvm_service.default_template())


def daemon_env(config: Config, ctx: Any) -> dict[str, str]:
    """The environment of the installed LaunchDaemon plist (its text values; empty without a plist)."""
    plist = service.read_plist(service.plist_path(config, ctx.host))
    env = plist.get("EnvironmentVariables") if plist is not None else None
    return {str(key): value for key, value in env.items() if isinstance(value, str)} if isinstance(env, dict) else {}


def daemon_path(config: Config, ctx: Any) -> str:
    """The `PATH` the daemon (and so the login) searches: the one of the installed plist, else the caller's."""
    found = daemon_env(config, ctx).get("PATH")
    return found if found is not None else str(ctx.host.env.get("PATH", ""))


def container_ready(image: str) -> str | None:
    """`login.container.ready` of the image on this host: None, or the reason it refuses (`login_container`)."""
    import asyncio  # noqa: PLC0415 - only the central executor's Linux host asks
    import tempfile  # noqa: PLC0415

    from agent_runner.login import container  # noqa: PLC0415
    from agent_runner.login.sandbox import SandboxError  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as empty:
        try:
            asyncio.run(container.ready(container.Docker(Path(empty)).call, image))
        except SandboxError as refused:
            return refused.reason
    return None


def held_after() -> int | None:
    """The hub's `decisions.vm_held_warn_s` kept in the home; None while it sent none (`doctor.storage`)."""
    try:
        return int(decisions.require(storage.AFTER_FIELD))
    except decisions.DecisionMissing:
        return None


def cmd_doctor(args: argparse.Namespace, ctx: Any) -> int:
    system = checks.check_os(ctx.host.platform, ctx.host.env)
    if system.result == checks.FAIL:
        # the configuration refuses other systems (`unsupported_os`): nothing else can be checked
        return _report(ctx, [system])
    config: Config = ctx.config(require=frozenset())
    if args.clear is not None:
        return _clear(config, ctx, args.clear)
    options = default_options()
    limactl = options.limactl or functools.partial(lima.run_limactl, env=dict(ctx.host.env))
    identity = ctx.identity(config)
    if config.container_host:
        # the central executor's Linux host runs no VM: no Lima, golden or work VM check, the login container instead
        found: list[checks.Check] = [system, checks.check_login_container(config, options.container or container_ready)]
    else:
        found = [system, checks.check_lima(limactl), checks.check_vz(limactl)]
    auth = "unknown"
    try:
        with store_cli.existing_store(config, ctx) as dsn:
            facts = checks.read_store(dsn, Path(lima_home(ctx.host.env)))
            if dsn is not None:  # the running server's answer, while the store is open
                auth = store_auth(config.pg_dir, dsn)
    except RunnerError:
        facts = checks.StoreFacts()
    read = checks.StateRead() if identity is None else checks.read_state(identity, options)
    found += [checks.check_store(facts, auth), checks.check_store_connections(facts)]
    if not config.container_host:
        found += [
            checks.check_golden(facts),
            checks.check_guest_stand(facts),
            checks.check_golden_disk(facts),
            checks.check_stopped_vms(facts, held_after(), options.wall()),
            checks.check_disk_room(options.disk(Path(lima_home(ctx.host.env)))),
            checks.check_landlock(facts, config.home / "golden"),
        ]
    found += [
        checks.check_login_cli(config, daemon_path(config, ctx), options.login_timeout),
        checks.check_program_login_cli(config, daemon_path(config, ctx), options.login_timeout),
        checks.check_hardware_only(
            # set in either source counts: an empty value of the plist does not hide the caller's
            {**ctx.host.env, **{name: value for name, value in daemon_env(config, ctx).items() if value}},
            daemon_path(config, ctx),
            config.home,
            facts,
            options.login_extra,
            central=checks.central_named(config.platform_root_key, identity, read, facts),
        ),
        *checks.check_hub(config, identity, options, read),
        checks.check_textfile(config.textfile_dir),
        checks.check_operator_subscriptions(config),
        checks.check_operator_github(config),
        checks.check_test_mode(config.test_mode),
    ]
    if config.container_host:
        found += [checks.check_open_files(facts), *checks.check_sync(facts)]
        return _report(ctx, found)
    slots = workvm_slots(config)
    boundary = options.boundary or read_boundary
    found += [
        checks.check_workvm_volume(config, slots, options.volume, options.fstab),
        checks.check_workvm_image(facts, slots, own_work_tag(config)),
        checks.check_workvm_boundary(config, slots, options.watcher_state, lambda: boundary(config)),
        checks.check_service_throttle(service.read_plist(service.plist_path(config, ctx.host))),
        checks.check_open_files(facts),
        checks.check_workvm_queue(facts),
        *checks.check_sync(facts),
    ]
    return _report(ctx, found)


def read_boundary(config: Config) -> firewall.Status | None:
    """The boundary check of the installed slot accounts as the daemon runs it (`workvm.service.boundary_status`,
    through `sudo -n`), HOT-57."""
    from agent_runner.workvm import service as workvm_service  # noqa: PLC0415 - the daemon's area, only here

    count = accounts.slot_count(capacity_module.physical_memory_mib(), config.memory_reserve_mib)
    planned = accounts.slot_accounts(config.vm_prefix, count, config.workvm_ssh_port_base)
    return workvm_service.boundary_status(workvm_service.installed_slots(planned))
