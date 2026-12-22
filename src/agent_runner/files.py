"""Open files of the daemon (HOT-61, 05-runner.md section 1.1).

launchd starts a daemon with 256 open files (`launchctl limit maxfiles`: soft 256, hard unlimited). The runner reached
that on 2026-12-02 with 212 to 244 descriptors (118 store connections, 19 HTTPS connections, 33 Unix sockets, 16 pipes
for 38 VMs) and every task that started a subprocess failed with `EMFILE`.

**Need** (`need`): what the largest build-out the runner allows can hold at once - `BASE_FILES` for the interpreter,
its libraries, logs and hub connections, one per store connection (`store.pool.store_size`, write and read lane
together), and `FILES_PER_VM` for every VM the host may ever run (`max_vms`: the count ceiling of `vm.capacity`,
`MEMORY_OVERCOMMIT` times the memory in VMs of `MIN_VM_MIB` with their host share, which the admission keeps also on
a measured host; session and work VMs alike). Measured: 38 VMs held about 100 descriptors beside the store, under 3
per VM; `FILES_PER_VM` is 16.
**Limit** (`limit_for`): `RESERVE_FACTOR` times the need, at least `FLOOR`, rounded up to `STEP`.

The daemon raises its own soft limit at start (`raise_limit`, so a runner started by hand gets the same; a soft limit
above the system's per-process maximum falls back to `OPEN_MAX`), and right after that `rlimits.bound_runner` makes
the soft limit it reached its hard limit as well (ADR-2020 L3), so neither the daemon nor a child (Go's `limactl`
raises its soft limit to the hard one) goes beyond. No LaunchDaemon plist names the limit any more:
launchd.plist(5) documents that `SoftResourceLimits.NumberOfFiles` of a system-wide daemon also sets the machine's
`kern.maxfiles` (until ADR-2020 ML-02 both plist writers put `plist_limit` there). `plist_limit` (from the host's
memory with an upper bound of the default pool, `plist_connections`) is the `LimitNOFILE` of the central executor's
systemd unit (`service.unit_text`), where it is the unit's own limit and no machine-wide value. The start logs
`runner.files limit=<soft> need=<need> wanted=<limit_for(need)>` and stores `<soft> <need>` under `STATE_KEY` in
`runner.sync_state` for `agent-runner doctor` (check `open_files`); a soft limit below the need also writes
`runner.alert open_files_limit_low`.

The task `files-watch` counts the open descriptors every `CHECK_S` and writes `runner.alert open_files_high open=<n>
limit=<soft> percent=<p>` once when they pass `ALERT_SHARE` of the limit (again only after they fell below
`REARM_SHARE`). The supervisor names `EMFILE`/`ENFILE` of a task (`exhausted`, `runner.alert open_files_exhausted`).

No code of the daemon waits with `select()` (it cannot take descriptors above 1023): asyncio uses kqueue on macOS,
`subprocess` waits with `poll`, psycopg and the HTTP clients run on asyncio; the `select` module appears only in the
login double of `agent_doubles`.
"""

from __future__ import annotations

import asyncio
import errno
import os
import resource
from typing import Any

from agent_runner.vm import capacity

BASE_FILES = 256
FILES_PER_VM = 16
MIN_VM_MIB = capacity.MIN_VM_MIB
"""The smallest VM counted for the bound (below every size the runner starts)."""
RESERVE_FACTOR = 4
FLOOR = 10240
STEP = 1024
OPEN_MAX = 10240
"""macOS's `OPEN_MAX`: the fallback when the system refuses a larger soft limit."""
UNLIMITED = 2**63 - 1
"""How an unlimited soft limit is logged and stored (macOS's own `RLIM_INFINITY`)."""
TASK_ALLOWANCE = 64
"""Daemon tasks counted for the plist's limit (the installer does not discover them; the daemon counts its own)."""
STATE_KEY = "open_files"
ALERT_SHARE = 0.7
REARM_SHARE = 0.6
CHECK_S = 30.0
FD_DIR = "/dev/fd"
EXHAUSTED = {errno.EMFILE: "too_many_open_files", errno.ENFILE: "too_many_open_files_in_system"}


def max_vms(memory_mib: int) -> int:
    """The most VMs a host of `memory_mib` may ever run (at least 1): the count ceiling of the admission
    (`vm.capacity.max_vms`), measured host or not."""
    return capacity.max_vms(memory_mib)


def need(connections: int, memory_mib: int) -> int:
    """Descriptors the largest build-out holds at once (module docstring)."""
    return BASE_FILES + connections + FILES_PER_VM * max_vms(memory_mib)


def limit_for(needed: int) -> int:
    """The limit for a need: `RESERVE_FACTOR` times it, at least `FLOOR`, rounded up to `STEP`."""
    wanted = max(FLOOR, needed * RESERVE_FACTOR)
    return -(-wanted // STEP) * STEP


def host_mib() -> int:
    """The host's memory in MiB (0 when the system does not say); the same as `store.pool.host_mib`, which this
    module does not import: the agent tool in the work image reaches it through `install` and carries no psycopg."""
    try:
        return int(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024))
    except (OSError, ValueError):
        return 0


def plist_connections(memory_mib: int) -> int:
    """An upper bound of the daemon's default pool (`store.pool.store_size` without a setting: one connection per
    task and one per GiB, at least 32): `TASK_ALLOWANCE` tasks, one per GiB and 32."""
    return TASK_ALLOWANCE + memory_mib // 1024 + 32


def plist_limit(memory_mib: int | None = None) -> int:
    """This host's limit with the default pool: `LimitNOFILE` of the central executor's systemd unit (module
    docstring; no LaunchDaemon plist carries it)."""
    memory = host_mib() if memory_mib is None else memory_mib
    return limit_for(need(plist_connections(memory), memory))


def soft_limit() -> int:
    return resource.getrlimit(resource.RLIMIT_NOFILE)[0]


def raise_limit(wanted: int) -> int:
    """Raise the soft limit of open files to `wanted` (never lower it, never above the hard limit); the soft limit
    in force afterwards. A refusal of the system falls back to `OPEN_MAX`, then leaves the limit as it is."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft != resource.RLIM_INFINITY and soft < wanted:
        ceiling = wanted if hard == resource.RLIM_INFINITY else min(wanted, hard)
        for value in [value for value in (ceiling, min(ceiling, OPEN_MAX)) if value > soft]:
            try:
                resource.setrlimit(resource.RLIMIT_NOFILE, (value, hard))
            except (ValueError, OSError):
                continue
            break
    return soft_limit()


def count_open(fd_dir: str = FD_DIR) -> int | None:
    """The open descriptors of this process; None when they cannot be counted (for example at the limit)."""
    try:
        return max(0, len(os.listdir(fd_dir)) - 1)  # less the one the listing itself opened
    except OSError:
        return None


def start(connections: int, log: Any, memory_mib: int | None = None) -> tuple[int, int]:
    """At daemon start: raise the limit for the daemon's `connections`, log it; `(soft limit, need)`."""
    needed = need(connections, host_mib() if memory_mib is None else memory_mib)
    wanted = limit_for(needed)
    limit = raise_limit(wanted)
    if limit == resource.RLIM_INFINITY:  # unlimited (Linux reports -1): no alarm, a number the doctor can read
        limit = UNLIMITED
    log.write(f"runner.files limit={limit} need={needed} wanted={wanted}\n")
    if limit < needed:
        log.write(f"runner.alert open_files_limit_low limit={limit} need={needed}\n")
    return limit, needed


def exhausted(exc: BaseException) -> str | None:
    """`EMFILE` or `ENFILE` when `exc` (or what caused it) ran out of descriptors, else None."""
    seen: BaseException | None = exc
    for _ in range(8):
        if seen is None:
            return None
        code = seen.errno if isinstance(seen, OSError) else None
        if code is not None and code in EXHAUSTED:
            return errno.errorcode[code]
        seen = seen.__cause__ or seen.__context__
    return None


def alert_line(task: str, code: str) -> str:
    """The alarm of a task that ran out of descriptors (supervisor), with the count and the limit in force."""
    found = count_open()
    reason = EXHAUSTED[getattr(errno, code)]
    opened = "unknown" if found is None else found
    return (
        f"runner.alert open_files_exhausted task={task} errno={code} reason={reason} open={opened} limit={soft_limit()}"
    )


class Watch:
    """The 70 % alarm (module docstring); `check()` is one look."""

    def __init__(self, log: Any, count: Any = count_open, limit: Any = soft_limit) -> None:
        self.log = log
        self.count = count
        self.limit = limit
        self.alerted = False

    def check(self) -> None:
        found, limit = self.count(), self.limit()
        if found is None or limit <= 0:
            return
        if not self.alerted and found > limit * ALERT_SHARE:
            self.alerted = True
            percent = found * 100 // limit
            self.log.write(f"runner.alert open_files_high open={found} limit={limit} percent={percent}\n")
            self.log.flush()
        elif self.alerted and found < limit * REARM_SHARE:
            self.alerted = False


async def watch(context: Any, *, check_s: float = CHECK_S, **options: Any) -> None:
    found = Watch(context.log, **options)
    while not context.stopping.is_set():
        found.check()
        await asyncio.sleep(check_s)


async def run(context: Any) -> None:
    await watch(context)
