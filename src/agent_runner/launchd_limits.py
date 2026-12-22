"""Hard launchd limits of the platform's LaunchDaemons on a runner device (ADR-2020 section 6 L2 and L3, package ML-02).

The owner's decision of 2026-12-22 (ADR-2020): the worst case of any failure is one blocked VM or one failed runner,
never a blocked macOS. Before the stall of a production runner device that day the process IDs advanced by about 500
every 20 seconds while the directory service stopped answering, and every process that waited for it stayed. Every
LaunchDaemon the platform installs on a runner device therefore names its limits in launchd.plist(5)'s
`SoftResourceLimits` and `HardResourceLimits`, so a runaway of the platform's own code is refused by the kernel at its
own account or process, long before it reaches the limits of the machine:

- `NumberOfProcesses` (setrlimit(2) `RLIMIT_NPROC`): the processes that may run at once under the real user ID of the
  daemon's account. The kernel counts every process of that user ID, whoever started it, and refuses a `fork` or
  `posix_spawn` of a process holding this limit with `EAGAIN` once the count reaches it (XNU `fork1`); the limit is
  inherited by every child. Consequences: the count is one per account, never one per daemon, so a daemon's limit
  must leave room for everything else that runs under its account; and the kernel exempts user ID 0, so a daemon that
  runs as root (the maintenance daemon, the watcher of the packet filter) cannot be bound this way at all - for those
  this module names no process count (a count there would bind only the children that switch to another account, and
  those by the whole count of that account, for example the runner's). A dedicated count for one daemon exists only as
  a dedicated account; the runner device's runner account is one (05-runner.md section 1.1), an own device's runner
  shares the owner's account (`shared`). Processes of a work VM's slot account (started through `sudo -u`) inherit
  the runner's limit and are counted under their own slot's user ID: each slot is bound on its own, one VM.
- `NumberOfFiles` (`RLIMIT_NOFILE`): the open descriptors of each single process. Soft and hard are the same, because
  the programs the daemons start raise their own soft limit to the hard one (Go, which `limactl` and its host agents
  are written in, does so at start; so does Node.js): without a hard limit every Lima host agent could hold the
  system's whole per-process maximum.
- `Core` 0: no core file. A daemon that crashes in a loop under launchd's `KeepAlive` writes none, so it cannot fill
  the disk of the device with them.

Soft and hard carry the same value: setrlimit(2) refuses a soft limit above the hard one, so a hard limit alone below
launchd's default soft limit (or one an operator set with `launchctl limit`) would not be applied; and an unprivileged
daemon cannot raise a hard limit, so its runaway cannot either. The kernel lowers a value above its own maximum
(`kern.maxprocperuid`, `kern.maxfilesperproc`) to that maximum; it never refuses it.

**The runner** (`runner_limits`, both writers of its plist: `service.plist_data` and `install.daemons.runner_plist`):

- open files: `files.limit_for(files.need(...))`, the limit HOT-61 already sets as the soft limit (`files.plist_limit`),
  counted with the larger of the default store pool's bound (`files.plist_connections`) and the setting
  `STORE_CONNECTIONS` of the plist's environment, so the daemon's own `files.start` never wants more than the plist
  allows. At least `files.FLOOR`, four times the largest build-out's need.
- processes: `runner_process_need` counts what the largest build-out the runner allows runs under its account at once:
  `RUNNER_OWN_PROCESSES` for the daemon and what it keeps besides its helpers (the workers of `contexts.offload`, the
  login programs), `HELPER_PROCESSES` for the helpers it starts and waits for (the bound of the runner's own spawner of
  pull request #2019, ML-01), the store - its server, its own processes (`STORE_OWN_PROCESSES`) and one backend per
  connection (the pool's bound as for the files, plus `STORE_EXTRA_CONNECTIONS`, the commands beside the daemon and
  PostgreSQL's reserved ones, `store.pool.server_connections`) - and `PROCESSES_PER_VM` for every VM the host may ever
  run (`files.max_vms`, the count ceiling of the admission). `runner_process_limit` takes `PROCESS_FACTOR` times that,
  at least `PROCESS_FLOOR`, rounded up to `PROCESS_STEP`, and at most `PROCESS_CEILING`. On an own device the owner's
  desktop session shares the account and is counted with `OWNER_SESSION_PROCESSES` under `SHARED_PROCESS_CEILING`.
  The ceiling wins where the computed need passes it (from about 128 GiB of memory): the count of VMs is the
  admission's bound in VMs of 2 GiB, which a device does not reach (2026-12-01: 54 VMs on 512 GiB), and a work VM's
  host agent runs under its slot's account, not the runner's. The ceiling keeps the runner's account well below
  macOS's own per-account maximum (`kern.maxprocperuid`, two thirds of `kern.maxproc`), so the rest of the machine -
  root, the operator's login, the slots - always keeps its processes. At the limit the runner's next start of a process
  fails with `EAGAIN`: the self-check names it `processes` and raises the alarm (`selfcheck.check`), the hub sees the
  runner fail, and the running VMs keep running.

**The root daemons** (`root_daemon_limits`: `swiss.dfx.agent-runner.maintenance`, `swiss.dfx.agent-runner.pf`): open
files `DAEMON_FILES` and no core file; no process count (above). `DAEMON_FILES` is macOS's `OPEN_MAX`, the same as the
runner's floor, far above what a shell loop of `pfctl` or a maintenance round holds (launchd's default soft limit of 256
served both until now) and room for `npm` and `limactl`, which the maintenance round starts as the owner and which raise
their soft limit to it.

**The CI controller** (`ci_limits`, `swiss.dfx.agent-ci` of `ci.install`): its own hidden account runs the controller
and nothing else, which starts no process (it talks to GitHub and to the runner's socket): `CI_PROCESSES` processes,
`DAEMON_FILES` open files, no core file.

Verified and assumed:

- Verified from the documentation and the kernel's source: the keys and their meaning (launchd.plist(5)), that
  `RLIMIT_NPROC` counts all processes of the real user ID against the parent's limit and exempts user ID 0 (XNU
  `bsd/kern/kern_fork.c` `fork1`), and that the kernel lowers a value above its maximum (XNU
  `bsd/kern/kern_resource.c` `dosetrlimit`).
- Assumed, not measured on a device: that launchd applies these keys to the job alone. launchd.plist(5) says that in a
  system-wide daemon they set `kern.maxfiles`/`kern.maxproc` (soft) or `kern.maxfilesperproc`/`kern.maxprocperuid`
  (hard) in addition; the open-source launchd writes those sysctls only for its own limits (`launchctl limit`, the
  former `/etc/launchd.conf`), and the runner's plist has carried `SoftResourceLimits` `NumberOfFiles` since HOT-61
  without a sign of a lowered `kern.maxfiles`. The values are chosen so that even that reading blocks nothing: every
  file limit is at least `files.FLOOR`, above the runner's need on every host, and every process count is at least
  `CI_PROCESSES`. The runbook's check after the installation reads the four sysctls (runner-installation.md).
- Assumed: the processes per VM of the runner's account (`PROCESSES_PER_VM`: the host agent, the virtualization
  service, Lima's SSH connections) and the store's own processes, counted from Lima's and PostgreSQL's documentation,
  not measured; the factor and the ceiling cover them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner import files

RUNNER_OWN_PROCESSES = 64
"""The daemon and what it keeps besides its helpers: the workers of `contexts.offload`, the login programs."""
HELPER_PROCESSES = 256
"""The helpers the runner starts and waits for: the bound of its spawner (`spawner.RUNNING_LIMIT`, pull request
#2019)."""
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
CORE_LIMIT = 0
"""No core file (module docstring)."""
STORE_CONNECTIONS_ENV = "AGENT_RUNNER_STORE_CONNECTIONS"
"""The runner's setting of its store pool in the plist's environment (`config.NAMES` `STORE_CONNECTIONS`)."""


def _both(limits: Mapping[str, int]) -> dict[str, dict[str, int]]:
    """The same limits as launchd's soft and hard ones (module docstring)."""
    return {"SoftResourceLimits": dict(limits), "HardResourceLimits": dict(limits)}


def configured_connections(env: Mapping[str, str]) -> int | None:
    """The store pool `STORE_CONNECTIONS` of a plist's environment; None when it is not set or no number."""
    value = env.get(STORE_CONNECTIONS_ENV, "").strip()
    return int(value) if value.isdigit() else None


def connections(memory_mib: int, configured: int | None = None) -> int:
    """The store connections the plist's limits are counted for: the default pool's bound, or a larger setting."""
    return max(files.plist_connections(memory_mib), configured or 0)


def runner_process_need(memory_mib: int, pool: int) -> int:
    """Processes the runner's largest build-out runs under its account at once (module docstring)."""
    store = STORE_OWN_PROCESSES + pool + STORE_EXTRA_CONNECTIONS
    return RUNNER_OWN_PROCESSES + HELPER_PROCESSES + store + PROCESSES_PER_VM * files.max_vms(memory_mib)


def runner_process_limit(memory_mib: int, pool: int, *, shared: bool = False) -> int:
    """`NumberOfProcesses` of the runner's account (module docstring); `shared`: the owner's account, own device."""
    wanted = runner_process_need(memory_mib, pool) * PROCESS_FACTOR + (OWNER_SESSION_PROCESSES if shared else 0)
    rounded = -(-max(PROCESS_FLOOR, wanted) // PROCESS_STEP) * PROCESS_STEP
    return min(SHARED_PROCESS_CEILING if shared else PROCESS_CEILING, rounded)


def runner_limits(
    memory_mib: int | None = None, configured: int | None = None, *, shared: bool = False
) -> dict[str, Any]:
    """The `SoftResourceLimits` and `HardResourceLimits` of the runner's LaunchDaemon on a host of `memory_mib` (this
    host's when None) with the store setting `configured` (module docstring)."""
    memory = files.host_mib() if memory_mib is None else memory_mib
    pool = connections(memory, configured)
    return _both(
        {
            "NumberOfProcesses": runner_process_limit(memory, pool, shared=shared),
            "NumberOfFiles": files.limit_for(files.need(pool, memory)),
            "Core": CORE_LIMIT,
        }
    )


def root_daemon_limits() -> dict[str, Any]:
    """The limits of a LaunchDaemon that runs as root: open files and no core file, no process count (module
    docstring)."""
    return _both({"NumberOfFiles": DAEMON_FILES, "Core": CORE_LIMIT})


def ci_limits() -> dict[str, Any]:
    """The limits of the CI controller's LaunchDaemon (module docstring)."""
    return _both({"NumberOfProcesses": CI_PROCESSES, "NumberOfFiles": DAEMON_FILES, "Core": CORE_LIMIT})
