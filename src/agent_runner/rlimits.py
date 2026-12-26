"""Each daemon of the platform on a runner device bounds itself at its start (ADR-2020 section 6 L2 and L3, ML-02).

The owner's decision of 2026-12-22 (ADR-2020): the worst case of any failure is one blocked VM or one failed runner,
never a blocked macOS. Before the stall of a production runner device that day the process IDs advanced by about 500
every 20 seconds while the directory service stopped answering, and every process that waited for it stayed. So every
daemon the platform runs on a runner device lowers its own resource limits with setrlimit(2) at its start, soft and
hard to the same value, and every process it starts inherits them:

- `RLIMIT_NPROC`: the processes that may run at once under the real user ID of the daemon's account. The kernel counts
  every process of that user ID, whoever started it, and refuses a `fork` or `posix_spawn` of a process holding this
  limit with `EAGAIN` once the count reaches it (XNU `fork1`, the same on macOS as on the BSDs). Consequences: the
  count is one per account, never one per daemon, so a limit must leave room for everything else that runs under the
  account; a dedicated count for one daemon exists only as a dedicated account (the runner device's runner account,
  the CI controller's `agentci`); and the kernel exempts user ID 0, so a daemon that runs as root (the maintenance
  daemon, the watcher of the packet filter) gets no process count - a count there would bind only children that
  switch to another account, by that account's whole count. Processes of a work VM's slot account (started through
  `sudo -u`) inherit the runner's limit and are counted under their own slot's user ID: each slot is bound on its own.
- `RLIMIT_NOFILE`: the open descriptors of each single process. Soft and hard alike, because the programs the daemons
  start raise their own soft limit to the hard one (Go, which `limactl` and its host agents are written in, and
  Node.js do so at start): without a hard limit every Lima host agent could hold the system's per-process maximum.
- `RLIMIT_CORE` 0: no core file, so a daemon that crashes in a loop under launchd's `KeepAlive` cannot fill the disk.

**Why not launchd's keys.** launchd.plist(5) documents that in a system-wide daemon `SoftResourceLimits` and
`HardResourceLimits` with `NumberOfFiles` and `NumberOfProcesses` also set the machine's `kern.maxfiles`,
`kern.maxfilesperproc`, `kern.maxproc` and `kern.maxprocperuid`: a limit meant for one daemon would then cap every
process of the machine, root included - a blocked macOS. No plist of the platform carries these keys (the runner's
plist carried `SoftResourceLimits.NumberOfFiles` from HOT-61 until this change); setrlimit(2) changes only the calling
process and its children, never a sysctl. `bound` only lowers: it sets soft and hard to the wanted value, at most the
current hard limit, and when the system refuses that (a soft limit above its per-process maximum) to at most the
current soft limit, which an unprivileged process may always do. A limit the process cannot get stays as it is.

The limits apply on macOS only, where the runner devices run (`active`); the central executor's Linux unit keeps its
own `LimitNOFILE` (`service.unit_text`), and a test process never bounds itself.

**The runner** (`bound_runner`, `lifecycle.run_daemon` right after `files.start`):

- open files: the soft limit `files.start` reached (HOT-61: four times the largest build-out's need, at least
  `files.FLOOR`) becomes the hard limit as well.
- processes: `runner_process_need` counts what the largest build-out the runner allows runs under its account at once:
  `RUNNER_OWN_PROCESSES` for the daemon and what it keeps besides its helpers (the workers of `contexts.offload`, the
  login programs), `HELPER_PROCESSES` for the helpers it starts and waits for (the bound of 256 running helpers that
  pull request #2019, ML-01, gives the runner's spawner: this change merges after #2019, and until #2019 is on the
  base the helpers are bounded only by this module's process limit), the store - its own processes
  (`STORE_OWN_PROCESSES`) and one backend per connection of the daemon's pool plus `STORE_EXTRA_CONNECTIONS`
  (`store.pool.server_connections`) - and `PROCESSES_PER_VM` for every VM the host may ever run (`files.max_vms`; it
  sizes the limits and admits no VM). `runner_process_limit` takes `PROCESS_FACTOR` times that, at least
  `PROCESS_FLOOR`, rounded up to `PROCESS_STEP`, at most `PROCESS_CEILING`.
  On an own device the runner runs as the owner (`run --account-shared`, written by `install.daemons.runner_plist`),
  whose desktop session shares the count: `OWNER_SESSION_PROCESSES` more, at most `SHARED_PROCESS_CEILING`.
  The ceiling wins where the computed need passes it (from about 128 GiB of memory): the count of VMs is the
  admission's bound in VMs of
  2 GiB, which a device does not reach (2026-12-01: 54 VMs on 512 GiB), and a work VM's host agent runs under its
  slot's account. The ceiling keeps the runner's account below macOS's own per-account maximum, so root, the operator's
  login and the slots always keep processes. At the limit the runner's next start of a process fails with `EAGAIN`:
  the self-check names it `processes` and raises the alarm (`selfcheck.check`), the hub sees the runner fail, and the
  running VMs keep running.
- the start logs `runner.limits processes=<hard> files=<hard> core=<hard>`.

**The root daemons**: the maintenance daemon (`bound_root` in `install.root.maintain`) and the watcher of the packet
filter (`shell_limits` at the top of its script, `workvm.firewall.watch_script`): `DAEMON_FILES` open files and no core
file. `DAEMON_FILES` is macOS's `OPEN_MAX`, the runner's floor, far above what a shell loop of `pfctl` or a maintenance
round holds (launchd's default soft limit of 256 served both until now) and room for `npm` and `limactl`, which the
maintenance round starts as the owner.

**The CI controller** (`bound_ci` in `ci.controller.main`, before the service runs): its own hidden account runs the
controller and nothing else, which starts no process: `CI_PROCESSES` processes, `DAEMON_FILES` open files, no core file;
the service logs `ci.limits processes=<hard> files=<hard> core=<hard>`.

Verified from the documentation and the kernel's source: launchd.plist(5)'s keys and their sysctl side effect, and
that `RLIMIT_NPROC` counts all processes of the real user ID against the parent's limit and exempts user ID 0 (XNU
`bsd/kern/kern_fork.c` `fork1`). Assumed, not measured on a device: the processes per VM of the runner's account
(`PROCESSES_PER_VM`: the host agent, the virtualization service, Lima's SSH connections) and the store's own processes,
from Lima's and PostgreSQL's documentation; `PROCESS_FACTOR` and the ceiling cover them.
"""

from __future__ import annotations

import os
import resource
import sys
from collections.abc import Callable, Mapping

from agent_runner import files

RUNNER_OWN_PROCESSES = 64
"""The daemon and what it keeps besides its helpers: the workers of `contexts.offload`, the login programs."""
HELPER_PROCESSES = 256
"""The helpers the runner starts and waits for: the bound of 256 running helpers that pull request #2019 (ML-01) gives
the runner's spawner; this change merges after #2019, and until #2019 is on the base the helpers are bounded only by
the process limit of this module."""
STORE_OWN_PROCESSES = 16
"""The store's server and its own processes: checkpointer, background and WAL writers, the autovacuum launcher and its
three workers, the logical replication launcher, the archiver."""
STORE_EXTRA_CONNECTIONS = 9
"""Backends beside the daemon's pool: `store.pool.OUTSIDE_RESERVE` (6) and `SUPERUSER_RESERVE` (3); this module does
not import `store.pool` (it needs psycopg, which the agent tool in the work image does not carry)."""
PROCESSES_PER_VM = 4
"""Processes of the runner's account per VM it runs: Lima's host agent, the virtualization service and Lima's SSH
connections (module docstring, assumed)."""
PROCESS_FACTOR = 2
"""How far the runner's process limit lies above its need (module docstring)."""
PROCESS_FLOOR = 1024
PROCESS_STEP = 256
PROCESS_CEILING = 2048
"""The highest process count of the runner's own account (module docstring): below macOS's per-account maximum."""
OWNER_SESSION_PROCESSES = 2048
"""The owner's desktop session on an own device, which shares the runner's account."""
SHARED_PROCESS_CEILING = 4096
"""The highest process count of an account the runner shares with the owner of an own device."""
DAEMON_FILES = files.OPEN_MAX
"""Open files of the root daemons and the CI controller: macOS's `OPEN_MAX`, the runner's floor (module docstring)."""
CI_PROCESSES = 128
"""Processes of the CI controller's own account: the controller alone, which starts none."""
NO_CORE = 0
"""No core file (module docstring)."""
PLATFORM = "darwin"
"""Where the daemons bound themselves: the macOS of a runner device (module docstring)."""

Log = Callable[[str], object]


def active(platform: str = sys.platform, env: Mapping[str, str] = os.environ) -> bool:
    """Whether this process bounds itself: on macOS, never in a test process (module docstring)."""
    return platform == PLATFORM and "PYTEST_CURRENT_TEST" not in env


def _finite(value: int) -> bool:
    return value != resource.RLIM_INFINITY and value >= 0


def bound(which: int, value: int) -> int:
    """Lower `which` to `value`, soft and hard alike, never above the current hard limit; when the system refuses that,
    to at most the current soft limit (module docstring). The hard limit in force afterwards."""
    soft, hard = resource.getrlimit(which)
    first = min([value, *([hard] if _finite(hard) else [])])
    for target in dict.fromkeys((first, min([first, *([soft] if _finite(soft) else [])]))):
        try:
            resource.setrlimit(which, (target, target))
        except (ValueError, OSError):
            continue
        break
    return resource.getrlimit(which)[1]


def runner_process_need(memory_mib: int, pool: int) -> int:
    """Processes the runner's largest build-out runs under its account at once (module docstring)."""
    store = STORE_OWN_PROCESSES + pool + STORE_EXTRA_CONNECTIONS
    return RUNNER_OWN_PROCESSES + HELPER_PROCESSES + store + PROCESSES_PER_VM * files.max_vms(memory_mib)


def runner_process_limit(memory_mib: int, pool: int, *, shared: bool = False) -> int:
    """`RLIMIT_NPROC` of the runner's account (module docstring); `shared`: the owner's account of an own device."""
    wanted = runner_process_need(memory_mib, pool) * PROCESS_FACTOR + (OWNER_SESSION_PROCESSES if shared else 0)
    rounded = -(-max(PROCESS_FLOOR, wanted) // PROCESS_STEP) * PROCESS_STEP
    return min(SHARED_PROCESS_CEILING if shared else PROCESS_CEILING, rounded)


def line(prefix: str, limits: Mapping[str, int]) -> str:
    """The log line of the limits a daemon runs with, `<prefix>.limits processes=<n> files=<n> core=<n>`."""
    return f"{prefix}.limits " + " ".join(f"{name}={value}" for name, value in limits.items())


def bound_runner(
    pool: int,
    open_files: int,
    write: Log,
    *,
    shared: bool = False,
    memory_mib: int | None = None,
    enabled: bool | None = None,
) -> dict[str, int] | None:
    """The runner bounds itself right after `files.start` reached `open_files` for its `pool` (module docstring) and
    writes the log line with `write` (a stream's `write`); the hard limits in force, None where it does not bound
    itself (`active`)."""
    if not (active() if enabled is None else enabled):
        return None
    memory = files.host_mib() if memory_mib is None else memory_mib
    limits = {
        "processes": bound(resource.RLIMIT_NPROC, runner_process_limit(memory, pool, shared=shared)),
        "files": bound(resource.RLIMIT_NOFILE, open_files),
        "core": bound(resource.RLIMIT_CORE, NO_CORE),
    }
    write(line("runner", limits) + "\n")
    return limits


def bound_root(*, enabled: bool | None = None) -> dict[str, int] | None:
    """A daemon that runs as root bounds its open files and core files, no processes (module docstring)."""
    if not (active() if enabled is None else enabled):
        return None
    return {"files": bound(resource.RLIMIT_NOFILE, DAEMON_FILES), "core": bound(resource.RLIMIT_CORE, NO_CORE)}


def bound_ci(log: Log, *, enabled: bool | None = None) -> dict[str, int] | None:
    """The CI controller bounds its account's processes, its open files and core files (module docstring) and logs
    them with `log` (one line without its end)."""
    if not (active() if enabled is None else enabled):
        return None
    limits = {
        "processes": bound(resource.RLIMIT_NPROC, CI_PROCESSES),
        "files": bound(resource.RLIMIT_NOFILE, DAEMON_FILES),
        "core": bound(resource.RLIMIT_CORE, NO_CORE),
    }
    log(line("ci", limits))
    return limits


def shell_limits(open_files: int = DAEMON_FILES) -> str:
    """The lines a root shell script of the platform starts with (module docstring): no core file, and `open_files`
    soft and hard (`ulimit` without `-S` or `-H` sets both); when the system refuses that, both to the current soft
    limit."""
    return f'ulimit -c {NO_CORE}\nulimit -n {open_files} 2>/dev/null || ulimit -n "$(ulimit -S -n)"\n'
