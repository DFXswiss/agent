# ADR-2020: A runner device runs only a minimal VM launcher on macOS

Status: Accepted (2026-12-22), the owner's decision after the stall of a production runner device; rule [E-96](../KONZEPT.md#e-96).
Sharpens [ADR-538](538-a-runner-is-only-hardware.md) §1 and §6, [ADR-820](820-a-device-decides-nothing.md) §3, [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) and [ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md) for the operating system of a runner device.
Corrects [ADR-059](059-work-vm-on-request.md) (the slot accounts, the egress watcher and the slot homes on macOS), [ADR-074](074-own-device-without-terminal.md) (the maintenance daemon and the payload of the runner on a platform device) and the runner's own PostgreSQL on macOS (05-runner.md section 1.4): each is today's state that this decision removes, never the target.
Builds on [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md): the minimum version of E-89 then applies to the launcher, the one program left on macOS, and rises for VM operation only.
Amended on 2026-12-23 (a decision taken in the sense of the owner's decision, which the owner may reverse): how the boot data of a start reach the VM, section "Amendment of 2026-12-23".
Amended on 2026-12-25 by the owner: one narrow exception, the update of the platform's own runner software by the device, section "Amendment of 2026-12-25".
Amended by [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) (2026-12-26): D-2020-15 (ML-22), the free figure orders devices, and no expected work VM is asked for beside a session.
Sharpened by [ADR-5880](5880-a-runner-device-manages-lima-vms-and-nothing-inside-them.md) (2027-01-02, rule [E-113](../KONZEPT.md#e-113)): the launcher manages Lima VMs and nothing inside them; the VM of a session is named by the hub, and the room of a VM for a session is never judged on macOS.

- [KONZEPT](../KONZEPT.md): [E-96](../KONZEPT.md#e-96), [E-62](../KONZEPT.md#e-62), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-88](../KONZEPT.md#e-88), [E-89](../KONZEPT.md#e-89), [E-92](../KONZEPT.md#e-92), [E-10](../KONZEPT.md#e-10)
- Deviates from DESIGN.md: no
- Summary: On the macOS of a runner device runs at most one very small program, the launcher, whose only job is to start, stop and delete Lima VMs for the hub and to report their states, the capacity and its health.
  All other agent logic runs on the hub wherever possible and inside a Lima VM where it must be on the device, never on macOS.
  The launcher is built so that the worst case of any failure is one blocked VM: no directory lookup, bounded process creation, bounded memory, files and threads, a time limit on every call, no local database, no per-slot accounts and a watchdog that needs no login.
  The inventory of what runs on macOS today and the work packages ML-01 to ML-22 are in [runner-host-inventory.md](../runner-host-inventory.md).

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-22

The owner's words, binding:

- „so ein hanger darf niemals passieren!“
- „die runner wie [a production runner device] dürfen auf dem macOS maximal eine ganz ganz kleine Software laufen haben die Lim VM Für Agent Hub startet und beendet bzw löscht. niemals mehr!“
- „die gesamte Agent Logik gehört wenn immer möglich in agent core in die Zentrale oder wenn nötig in die Lim VM hinein, nicht ins MacOS.“
- „Das ganze muss vollständig robust gebaut sein, so dass im schlimmsten Fall eine LIM VM Blockiert, aber eine Blockierung auf MacOS Ebene darf niemals passieren!“

Note: in the second quote the name of the device is replaced by `[a production runner device]`, because this repository is public; nothing else is changed.
„Lim VM“ and „LIM VM“ stand for Lima VM, „agent core“ and „die Zentrale“ for the hub.

Meaning:

1. On the macOS of a runner device runs at most one very small program whose only job is to start, stop and delete Lima VMs for the platform; nothing else of the platform runs on macOS.
2. All agent logic belongs on the hub wherever possible, inside a Lima VM where it must be on the device, never on macOS.
3. The worst case of any failure is one blocked VM; a blockage at the level of macOS must be impossible by construction.

### Second owner decision of 2026-12-22: every VM is interchangeable

The owner's words, binding; they sharpen rule [E-78](../KONZEPT.md#e-78) point 6 and are recorded there as a dated sharpening:

- „die anforderung ist klar! alle VM müssen austauschbar sein, es muss vollständig egal sein auf welchem gerät die vm läuft, sowas wie "ich starte nur auf meinem bestehenden gerät" darf es nicht geben“

Meaning:

1. Every VM is interchangeable: session VMs, work VMs, test, CI and browser VMs and child sessions alike.
2. It must not matter at all on which device a VM runs; no start may be bound to the device its session already runs on.
3. Every text that states such a binding as a rule describes today's state, an open deviation of E-78, and names the package that ends it (decision D-2020-14).

### Third owner decision of 2026-12-22: one figure of how free a device is

The owner's words, binding, said about one figure of a device's free capacity (1 fully free, 0 at the limit) that also counts the disk; recorded in [E-71](../KONZEPT.md#e-71) as a dated change:

- „die agent api muss doch wissen wie stark die runner frei sind, dafür braucht es doch diese zahl“

Meaning: the hub computes that figure for every device every 15 seconds, stores it and serves it through the Agent API, and the placement goes by it (decision D-2020-15, packages ML-21 and ML-22).

## Context

On 2026-12-22 from 00:22:38 local time the directory service of a production runner device (`opendirectoryd`) answered no user or group lookup any more (`kauth_map_identifier`, `getpwuid`, `getpwnam` ended with `ODErrorPluginOperationTimeout` after about 280 to 330 seconds).
Every process that needed such a lookup stalled with it: the runner (`python3.12`), `pg_ctl`, `sudo`, `df`, the `xpcproxy` of the runner's LaunchDaemon and every SSH login.
The runner restarted itself at 00:26:39 (exit 75); launchd's `xpcproxy` then ended with exit 78 after 291 seconds.
The machine stayed up: it answered pings, its metrics exporter reported, its load was about 1.0 and memory and disk were free.
Nobody could log in for about 13 hours; a power cycle ended it.
In the three minutes before, the process IDs advanced by several thousand, about 500 new processes every 20 seconds.

What runs on that macOS today is listed completely in [runner-host-inventory.md](../runner-host-inventory.md).
It is the runner with its 42 daemon tasks and about 49 processes, its own PostgreSQL cluster, up to 250 slot accounts (six on that device) and the Lima host agents.
Beside it run a root watcher of the packet filter every 2 seconds and a root maintenance daemon, with sudo rules, wrapper scripts, an APFS volume with an `fstab` entry and, outside this repository, the operator's own scripts.
Many of these start processes as other accounts (`sudo -n -u <slot account>`) or look accounts up by name (`id -u`, `pwd`, `grp`, `dscl`), and each such process asks the directory service.

The root-cause analysis from the code and the first fix are in pull request #2019 (no directory lookup and bounded process creation on the host per VM call); this decision does not repeat them.
What the data of the device itself prove follows below.
A fix of today's runner lowers the risk, but it cannot make a blockage of macOS impossible as long as a large program with many tasks runs there: the owner decided that it does not.

### What the device data prove

The data were read from the device after its power cycle, read-only, on 2026-12-22.
Times in this section are UTC; local time was one hour later, so the stall began at 23:22:38 UTC on 2026-12-21.
No spindump and no sysdiagnose of the stall exist.
Each statement about the runner was checked against its code on `develop`; the device ran an older release, before #2019, whose line numbers differ slightly.

Proven:

1. **The process table was not exhausted.**
   Processes were still created during the stall: launchd's `xpcproxy` for the runner at 23:26:39, the operator's interval jobs every 15 seconds, and the process IDs 3728, 3738 and 3739 within 40 seconds.
   A full table (`kern.maxproc` 8000) refuses every new process.
2. **The order of events.**
   - Until 23:22:28 the process IDs advanced by about 500 every 20 seconds; after it they almost stopped.
   - At 23:22:34 to 23:22:35 the runner's outcome round wrote 26 of its 36 `runner.contexts` lines of 23:19 to 23:23; each line follows reads of the runner's store, so its event loop and its store still answered then.
   - At 23:22:38.951 `opendirectoryd` answered its last lookup (`kauth_map_identifier`, asked by a `bash` that launchd had just started for a 15-second interval job of the operator).
   - From about 23:22:37 a metrics round of the runner did not end: its look at the volume of the slot homes (`diskutil list -plist`, limit 30 seconds) gave no answer it could read (`runner.alert workvm_volume problem=unreadable`), and the alarm that followed waited for a connection of the store (`runner.alert metrics_stalled after_s=60`, at `contextlib` `__aenter__` in `device_alert`).
   - These lines were written from 23:23:37.555 on, beside a `limactl delete` that ran into its limit (`lima_timeout`), a failed connection to the hub (`hub_unreachable`, `ws_failed`) and one read of the central approval policy file on the event loop that took 1.7 seconds (`loop_stalled` in `approval_policy` `load`).
   - At 23:26:39 the runner ended itself with exit 75 (`supervisor.EXIT_RESTART`, a self-restart).
   - Its restart ended in `xpcproxy` with exit 78 after 291837 ms, waiting on `opendirectoryd` for the plist's `UserName` (its resolution or `initgroups`, D-2020-16).
   - The requests the unified log names from 23:29:31 on had begun 290 to 310 seconds earlier, the one of `python3.12` at about 23:24:39; the operator's interval jobs then took 285 to 311 seconds each instead of under one second.
3. **The alarm and the outcome round the log names create no process and look up no account.**
   `device_alert` (`workvm/service.py`, the frames of `metrics_stalled`) writes one audit row into the store's outbox: it waited for a connection of the store.
   The other two lines of the runner's own work start one process each with a time limit: the look at the volume (`volume.keep_in_place`, `/usr/sbin/diskutil` through `spawner.run`, 30 seconds; a remount would run `sudo -n`, itself a directory lookup) and the deletion of a work VM (`limactl`, `lima_timeout`).
   The outcome round (`contexts/outcomes.py`, the lines `pr_outcome_unread` and `pr_reviews_unread` with `identity_github_not_connected`) runs every 300 seconds, reads at most 20 pull requests per round and the review facts only of merged pull requests the hub asked for, and here failed in the identity resolution before any request to GitHub.
   So 26 lines in half a second are the failures of one round, not a loop without a bound; the round moves to the hub with package P8 of [runner-coordination-inventory.md](../runner-coordination-inventory.md).
   No other line of the log shows a loop that repeats fast: the task wipe waits up to an hour between attempts (`taskwipe/wipe.py` `RETRY_MAX_S`, so `attempts=253` counts about ten days of retries), and `runner.sync`, `runner.alert` and `runner.pings` wrote 25 lines in four minutes together.
4. **`opendirectoryd` itself failed.**
   Beside `ODErrorPluginOperationTimeout` it logged `excessive time in seconds` and `requests finish called more than once`, an error inside the service, not only callers waiting in a queue.

Consistent with the data, not proven:

- The HOT-61 key did not lower the machine's limits on this device; the candidate of D-2020-12 is not supported, but not refuted.
  After the reboot of 2026-12-22 12:11 UTC, with the runner's plist still carrying `SoftResourceLimits.NumberOfFiles` (10240 to 33792), `sysctl` read `kern.maxfiles` 245760, `kern.maxfilesperproc` 122880, `kern.maxproc` 8000 and `kern.maxprocperuid` 5333, the defaults of macOS.
  That shows the documented effect did not happen after that boot; it does not show what the install's `launchctl bootstrap` set before the stall, and it was not recorded whether the runner's job was loaded when `sysctl` was read.
  The check that settles it: on a test device, bootstrap a daemon with the key and read `kern.maxfiles` before and after, and again after a reboot.
  Removing every launchd limit key (ML-02, #2031) stays right either way, because launchd.plist(5) documents the machine-wide effect.
- The exit 75 was the restart the metrics watchdog asks for after three stalled rounds of 60 seconds (from about 23:22:37 to 23:25:37).
  The code ends with exit 75 for other reasons too (`metrics_stuck`, the self-check's `threads`, `open_files` or `memory`, `vm_class`), and the runner log of the data ends at 23:23.
  The 62 seconds from 23:25:37 to 23:26:39 are longer than the stop's 10 seconds; the line `runner.alert self_restart reason=...` of the log after 23:23 decides it.
- `kauth_map_identifier` is a request of the kernel to `opendirectoryd` (an identity or a group membership the kernel resolves, for example for the access check of a file the process opens), not a call of the program's own code.
  The `python3.12` request and the 1.7 seconds of one file read fit it.
  A program that launchd starts with a `UserName` runs after `initgroups`, which lets the kernel resolve its group memberships through `opendirectoryd`; the launcher's `setgroups` with an empty list (D-2020-16) is meant to leave that out, and the rehearsal of L10 checks it on a device.
- The runner ended at 23:26:39, yet a `python3.12` request was still active at 23:29:31: either `opendirectoryd` kept it past its caller, or it came from another Python process (the root maintenance daemon is one); the process ID of that log line decides it.

Open:

1. **Whose processes the about 500 per 20 seconds were.**
   By its code the runner created about 210 per 20 seconds with six work VMs (#2019); the operator's 15-second jobs and every other program are not counted.
   Needed on today's devices: the unified log of process starts of those minutes (`log show` with the predicate of `exec` events) or the gap of process IDs between two process tables.
   A snapshot of D-2020-17 shows only the processes alive at its moment, with parent, numeric user and start time, which covers long-lived processes and their spawners but not short-lived ones, and it comes only with the launcher (ML-04).
2. **Why `opendirectoryd` broke.**
   About ten lookups a second from the runner (#2019) are no load for a directory service, and the plugin that timed out is not named.
   Needed: a spindump or `log collect` during a stall, the search path (`dscl /Search -read / CSPSearchPath`) and the lines of the plugin.
3. **Why the connection to the hub failed at 23:23:37.**
   The data do not say whether name resolution, the network or the waiting process failed it.

## Decision

### 1. The rule

1. **One program on macOS.**
   On the macOS of a runner device the platform runs exactly one program, the launcher of section 3, as one LaunchDaemon.
   No other program, daemon, periodic job, account, sudo rule, database or script of the platform is installed or run there.
2. **Logic on the hub, else in a VM.**
   Every other function of today's runner moves to the hub (or, for content the hub must not read, to the central executor of ADR-538) wherever possible.
   What must run on the device runs inside a Lima VM: the session's own VM for what belongs to the session, never one VM for the whole device as the target (decision D-2020-5).
3. **The worst case is one blocked VM.**
   No failure of the hub, of the network, of a VM, of a guest, of Lima or of the launcher itself may block macOS.
   A failure may block one VM; the launcher reports it, the hub decides, and the other VMs keep running.
   The hard limits of section 6 make this true by construction, and each has a test.
4. **No exception.**
   Only the owner changes this rule; a task order, an ADR, a runbook or a review grants none.
   What contradicts it today is an open deviation ([KONZEPT part D](../KONZEPT.md#d-offen), row on E-78 and E-96): it is removed by the work packages and never set up again or extended.
5. **One job, and the same device after every VM** (amendment of 2026-12-26, [E-96](../KONZEPT.md#e-96)).
   A runner device only hosts Lima VMs.
   After a VM ended, the disk, directories, volumes, accounts and processes of the device and the hub's reservations on it are as before the VM started.
   The base state that must exist before a start is macOS, Lima, the launcher, its update service (amendment of 2026-12-25) and one current boot image per kind of VM; it is listed, its size is stated, and it never grows with the number of VMs that ran.
   Only the packages this job needs are installed.
   The launcher's order "stop a VM" (section 3 point 2) keeps a disk, so a stopped VM is a VM that has not ended; how long one may stay stopped is open for the owner (O-2020-5).

### 2. Scope

- Every runner device of the platform, whatever its class (M5, M6), also a device added under the exception of 2026-12-16 (E-78).
- Devices of an organization (own Macs of [ADR-074](074-own-device-without-terminal.md)) and the controller of dedicated Macs: open decision O-2020-4.
- Not in scope: the central executor's Linux host (ADR-538 §2), which is no runner device, and what runs inside a VM.

### 3. The launcher: its closed list of functions

The launcher carries out exactly these orders of the hub and nothing else; an order of another kind is refused and reported (`order_unknown`).

1. **Start a VM.**
   The order names the VM's name, the image by its address and SHA-256, the cores, the memory and the disk of the class table (E-84), the network of section 6 (L8) and the VM's boot data.
   The launcher fetches the image when it does not hold it (checked by its SHA-256 before use), creates the instance from it with exactly these values and starts it.
   The boot data reach the VM unchanged (cloud-init user data); the launcher neither reads nor keeps them (decision D-2020-9).
2. **Stop a VM.**
   The order names the VM; the launcher stops it and keeps its disk.
3. **Delete a VM or an image.**
   The order names the VM or the image; the launcher deletes it with its files.
4. **Report.**
   Every 15 seconds (E-71) and after every order the launcher sends the hub its report: the state of every VM it holds as Lima writes it (`Running`, `Stopped`, `Broken`) and the result of every order by its ID.
   The report also carries the capacity (cores, memory, the free disk of the VM volume, the measured load of E-71) and the launcher's health (its version, its uptime, its own memory, threads, open files and processes, the counters of section 6).

That is all.
The launcher decides nothing (E-76): it does not choose, queue, retry, time out a VM by its own rule, clean up by its own rule or stop a VM because the hub is unreachable.
A VM keeps running until the hub orders its stop or delete; while the hub is unreachable the launcher keeps its VMs as they are and keeps trying to report.
It measures only by these system calls of the kernel, never by starting a program: `sysctl` (cores, memory size), `host_statistics` (CPU and memory use), `statfs` (the free space and size of the volume of its Lima home), `fstatat` (the allocated blocks of each VM's disk) and `proc_pid_rusage` (its own children).
Its evidence snapshot (D-2020-17) also reads `sysctl` `KERN_PROC_ALL` and `kern.num_files`, `kern.maxfiles`, `kern.maxproc` and `kern.maxprocperuid`, only when its watchdog fires or a `limactl` call hits its deadline (L4).

### 4. Interface to the hub

- **Authentication as a device.**
  The launcher signs every request with its device key (Ed25519, a file 0600 of its own account), the key of A25 point 2 that only shows that it is a device of the platform, opens nothing and can be re-issued at any time without loss.
  Enrollment is today's enrollment of a device (05-runner.md section 2.1) with an enrollment code, once.
- **Orders.**
  The launcher opens one outbound connection to the hub (HTTPS, a long poll or a WebSocket, each read with a time limit) and receives orders.
  Each order carries an ID, the kind (`start`, `stop`, `delete`), its parameters and the hub's signature; the launcher checks the signature and the closed schema before it acts (the zero-trust check ADR-820 §3 keeps on the device) and refuses every other order.
  An order is idempotent by its ID: a repeated order returns the recorded result, and after a restart the launcher reads what exists from Lima's instance directories.
- **What it sends.**
  The report of section 3 point 4 and the result of each order (`done`, or `failed` with a closed code and the bounded tail of `limactl`'s error).
  It sends no content of a VM, no log of a VM and no credential.
- **No listener.**
  The launcher opens no listening socket; nothing can connect to it.
- **No data path.**
  Data between the platform and a VM never pass through the launcher: the guest of each VM speaks to the hub itself (decision D-2020-7).

### 5. Updates

- The launcher never updates itself and holds no update logic (decision D-2020-6).
- A release replaces it: the release's device step (today `scripts/release/runner_update.py`, the operator's remote access of A25 point 4) installs the signed binary of the release, checks its SHA-256 and the release key's signature, and restarts the LaunchDaemon; running VMs keep running across the restart, as Lima's host agents do not belong to the launcher's process.
- The launcher reports its version; the hub's minimum of E-89 applies to it and rises only for VM operation (ADR-1932), which is all the launcher does.
- Because the list of functions is closed, a release changes the launcher rarely; a hub release never needs one.

### 6. Hard limits that make a blockage of macOS impossible

Each limit names the mechanism that enforces it and the test that proves it; the tests are written with the launcher (package ML-04).

- **L1 No directory lookup at run time.**
  - Mechanism: the launcher's job names no `UserName`, `GroupName` or `InitGroups`, because with a `UserName` launchd's `xpcproxy` resolves the name and calls `initgroups` before the program runs - a directory lookup, the one that ended the runner's daemon with exit 78 in the stall (decision D-2020-16).
    launchd starts the launcher as root, and its first act, before it reads its configuration or opens a connection, is `setgroups` with an empty list, then `setgid` and `setuid` to the fixed numeric IDs compiled into its configuration; after that it never regains root.
    It uses numeric IDs only, calls no `getpwnam`, `getpwuid`, `getgrnam`, `getgrgid`, `getlogin`, `initgroups` or `mbr_*` function, imports no `os/user`, and starts no `id`, `dscl`, `dseditgroup`, `sysadminctl`, `sudo` or `login`.
  - Test: `tests/platform/launcher/test_no_directory_lookup.py` checks the dependency list of the build, the source, the symbols the built binary imports and that the plist names no `UserName`, `GroupName` or `InitGroups`.
- **L2 Bounded process creation.**
  - Mechanism: the launcher starts only `limactl` by its absolute path, at most 4 at a time and at most 60 per minute; Lima keeps one host agent per running VM, and the number of VMs is bounded by the class table of the device.
    At its start the launcher lowers its own `RLIMIT_NPROC` with `setrlimit`, soft and hard alike, so the kernel refuses every further process of its account, even after a defect.
    That limit counts every process of the real user ID, the Lima host agents included, so it is sized for the host agents of every VM the device's class table can run plus the 4 short calls and a fixed margin (decision D-2020-12).
    No plist names a launchd limit key, because such a key bounds all of macOS instead of the launcher (D-2020-12).
  - Test: `launcher/internal/spawn/budget_test.go` (the budget refuses and reports the 5th concurrent and the 61st start in a minute), `launcher/internal/limits/rlimit_test.go` (the limits set at start and their figure) and `tests/platform/launcher/test_plist.py` (no `SoftResourceLimits` or `HardResourceLimits` in the plist).
- **L3 Bounded memory, files and threads.**
  - Mechanism: a fixed memory limit of the runtime with an exit above it, a fixed cap of threads with an exit above it, and `RLIMIT_NOFILE` and `RLIMIT_CORE` (0) that the launcher lowers itself at its start, never through launchd (D-2020-12); an exit is a restart by launchd (L7).
  - Test: `launcher/internal/limits/limits_test.go`, `launcher/internal/limits/rlimit_test.go` and `tests/platform/launcher/test_plist.py`.
- **L4 Every call with a time limit.**
  - Mechanism: every `limactl` call runs in its own process group with a deadline and is killed with its group at the deadline; every request to the hub, every DNS resolution and every image download has a deadline; a call that stalls fails that one order visibly (`deadline`), never the launcher.
  - Test: `launcher/internal/lima/deadline_test.go` (a `limactl` double that never returns is killed with its children at the deadline, and the next order runs) and `tests/platform/launcher/test_every_call_has_deadline.py` (no process start and no network call without a deadline in the source).
- **L5 No local database.**
  - Mechanism: the launcher keeps no database and no journal; its only files are its key, its fixed configuration and one log of bounded size, and Lima's instance directories are the state of the VMs.
  - Test: `tests/platform/launcher/test_no_local_database.py` (no database dependency or file) and `launcher/internal/state/rebuild_test.go` (a restart rebuilds the report from the instance directories alone).
- **L6 One account, no sudo, no per-slot accounts.**
  - Mechanism: the installation creates one unprivileged account for the launcher with a fixed numeric ID and nothing else; there is no sudo rule, no wrapper and no slot account, and every VM runs as that account.
    The launcher changes its identity exactly once, at its start, from root to that account by its numeric IDs (L1, D-2020-16), and never again.
  - Test: `tests/platform/launcher/test_one_account.py` (the installation creates exactly one account and no file below `/etc/sudoers.d`) and `launcher/internal/identity/drop_test.go`.
    The latter checks that the first act of `main` is `setgroups` with an empty list, `setgid` and `setuid` to the configured numeric IDs; that afterwards the real, effective and saved IDs are that account's, the supplementary groups are empty and a `setuid(0)` fails; and that no other call in the source changes the identity.
- **L7 A watchdog that needs no login.**
  - Mechanism: the main loop beats every second; a separate watchdog ends the process when the beat stops for 30 seconds, and launchd's `KeepAlive` starts it again; the hub sees the missing report and gives the device's new work to another device (E-78 point 6).
    The restart needs no directory lookup either: the job names no `UserName` (L1, D-2020-16), so `xpcproxy` resolves no account before the launcher runs.
    Before it ends the process, and when a `limactl` call runs into its deadline (L4), the watchdog writes one snapshot of the machine into its log, by system calls only (D-2020-17).
  - Test: `launcher/internal/watchdog/watchdog_test.go` (a stalled loop ends the process within the limit), `launcher/internal/watchdog/evidence_test.go` (D-2020-17) and `tests/platform/launcher/test_plist.py` (`KeepAlive`, `RunAtLoad`, `AbandonProcessGroup`).
- **L8 A closed surface.**
  - Mechanism: no listening socket, the three order kinds of section 3, a closed report, and the network of the VMs as open decision O-2020-2 sets it, loaded once at the installation and never changed by a process at run time.
  - Test: `tests/platform/launcher/test_closed_surface.py` and `launcher/internal/orders/orders_test.go` (an unknown kind, an unsigned order and an order outside the schema are refused).
- **L9 Bounded output.**
  - Mechanism: one log file of fixed size, overwritten in a ring; no log of a VM passes through the launcher.
  - Test: `launcher/internal/logs/ring_test.go`.
- **L10 Proven on a device.**
  - Mechanism: a rehearsal on a test device stops the directory service (`opendirectoryd`) for ten minutes while VMs run, and the launcher keeps reporting, its running VMs keep running, and every order that needs `limactl` fails by its deadline instead of hanging.
    During the stop the rehearsal also restarts the launcher (`launchctl kickstart -k`) and kills it once so that `KeepAlive` starts it; both times it is running and reporting within 30 seconds, never ended by `xpcproxy` (exit 78).
  - Test: the manual check `images/launcher/stall-rehearsal.sh`, run once per macOS release and Lima version before a release that changes either.

Whether `limactl` itself looks up its user is measured in ML-04 on the pinned Lima build; if it does, a stalled directory service fails that one call by L4 and blocks no other part.

### 7. Where everything else goes

- The rows of [runner-host-inventory.md](../runner-host-inventory.md) name the target of every item that runs on macOS today: the hub, inside a Lima VM, or the launcher.
- Coordination goes to the hub by the packages P1 to P12 of ADR-1316 ([runner-coordination-inventory.md](../runner-coordination-inventory.md)).
- Decisions go to the hub by the packages WP-00 to WP-34 of ADR-820 ([runner-logic-inventory.md](../runner-logic-inventory.md)).
- Credential functions go to the central executor by the packages P1 to P7 of ADR-538.
- What is left of the runner after these packages is execution: the session of a task, which runs in its own VM with its guest agent speaking to the hub, and the VM life cycle, which the launcher carries out.
- The placement of a work VM, a test run, a browser VM, a CI check and a child session on any device with room (E-78 point 6 as sharpened on 2026-12-22, the gaps V1 to V6 of ADR-1774) is the packages ML-17 to ML-20, first after ML-01 (D-2020-14), with the workspace of D-2020-13; the four defects of the hub's work start admission found on 2026-12-22 are ML-14 to ML-16.
  The inventory's section "Placement of work on any device" holds the production figures of that day.
- The free capacity of every device (D-2020-15) is computed, stored and served by ML-21, and the placement goes by it with ML-22, both with the placement packages right after ML-01.

### 8. Decisions taken in the sense of the owner's decision

The owner may reverse each of them.

- **D-2020-1 One small binary.**
  The launcher is one binary of Go without an interpreter, a virtual environment or a package manager on the device, the language Lima itself is written in.
  Reason: today's payload ships a Python interpreter, its libraries and PostgreSQL; a single binary is what "ganz ganz kleine Software" asks for, and every limit of section 6 can be checked on it.
- **D-2020-2 One fixed account, numeric IDs only.**
  The launcher reaches that account by its numeric IDs itself, never by a name launchd resolves (D-2020-16).
  Reason: the stall began with directory lookups of many processes running as many accounts (L1, L6).
- **D-2020-3 No database on macOS.**
  The launcher keeps none, and the runner's PostgreSQL cluster leaves macOS with the runner.
  Reason: the cluster's tools stalled with the directory service, and Lima's instance directories already hold the state of the VMs.
- **D-2020-4 The local database of E-78 point 2 lies inside the VMs.**
  E-78 point 2 asks that a started task goes on while the hub is unreachable and that the device writes everything locally and synchronizes it.
  Under this decision a VM keeps what it needs inside itself (the guest's own journal) and synchronizes it with the hub itself; the launcher keeps its VMs running while the hub is unreachable and has nothing to synchronize besides its report.
  Reason: "wenn nötig in die Lim VM hinein"; the property of E-78 stays, its place changes.
- **D-2020-5 No VM for the whole device as the target; one only as a transition.**
  The target is the hub plus the guest of each VM.
  As a transition, the functions of today's runner that are not moved yet may run inside one Lima VM of the device (package ML-11), so they leave macOS before every package is done; that VM is listed as a gap until it is gone.
  Reason: a VM that carries the whole device would make its blockage the blockage of every VM of the device, which the third point of the owner's decision excludes as the target.
- **D-2020-6 No self-update.**
  Reason: an updater is a second function with root, files and a time window; the release's device step already exists.
- **D-2020-7 The guest speaks to the hub itself.**
  Today the runner reaches each guest through the socket Lima forwards to the host and carries the session's data; the guest connects to the hub itself instead, through the VM's network, as E-92 asks.
  Reason: the launcher then carries no data and opens no channel into a VM (L8).
- **D-2020-8 Images are built centrally and fetched by their digest.**
  Today the golden and the work image are built on the device (`vm/golden.py`, `workvm/image.py`); a build runs in a build VM the hub orders (ADR-538 §4c), and a device fetches the result by its address and SHA-256 as part of a start.
- **D-2020-9 The boot data of a VM pass through once.**
  The hub's start order carries the VM's boot data with a single-use enrollment code of that VM, valid for minutes; the VM creates its own key at its first boot and signs in with it.
  Reason: a key created in a VM and ending with it is no key of the device (A25 point 2), and the code opens nothing but that one first sign-in.
- **D-2020-10 No profiling on macOS.**
  The host profiler (py-spy, its wrapper and its sudo rule, ADR-465) goes with the runner; the guest's own profiler stays inside the VM.
- **D-2020-11 Corrections mark today's state.**
  Where a specification, ADR or runbook describes the runner, its accounts or its database on macOS, it now says that this is today's state that ADR-2020 removes, never the target (section 10).
- **D-2020-12 Host agents outlive a restart of the launcher; the launcher bounds itself, never through launchd.**
  The launcher's plist sets `AbandonProcessGroup` to true, and every `limactl` call starts in a process group of its own, so launchd does not kill the Lima host agents when the launcher exits or is restarted (L7, section 5).
  The deadline of L4 still kills the group of a stalled short call; a host agent ends only by a stop or delete order.
  No plist of the platform names a launchd limit key (`SoftResourceLimits`, `HardResourceLimits`).
  launchd.plist(5) documents that in a system daemon `NumberOfFiles` and `NumberOfProcesses` also set `kern.maxfiles`, `kern.maxfilesperproc`, `kern.maxproc` and `kern.maxprocperuid` for the whole machine, so a value too low blocks all of macOS.
  Pull request #2031 (ML-02) removes every such key from today's plists, the runner's `NumberOfFiles` of HOT-61 included; it was a candidate contributor to the stall, which the device data do not support for that stall (Context, "What the device data prove").
  At its start the launcher lowers its own `RLIMIT_NPROC`, `RLIMIT_NOFILE` and `RLIMIT_CORE` (0) with `setrlimit`, soft and hard alike; that changes only its own process and the processes it starts.
  `RLIMIT_NPROC` counts every process of the real user ID, so its value is the host agents of every VM the class table of the device allows plus the 4 short calls and a fixed margin.
  `RLIMIT_NOFILE` holds per process and is inherited, so it is sized for one Lima host agent as well as for the launcher, because Lima's Go programs raise their soft limit to the inherited hard one.
  `tests/platform/launcher/test_plist.py` checks that the plist sets `AbandonProcessGroup` and names no limit key, and `launcher/internal/limits/rlimit_test.go` checks the three limits and their figures.
  Reason: a restart of the launcher must not end running VMs, a limit sized for the launcher alone would refuse the start of a VM the device has room for, and a limit through launchd would bound macOS instead of the launcher.
- **D-2020-13 A session's workspace and calls reach a VM on another device through a relay of the hub that stores nothing.**
  A work VM, a test run or a CI check may run on another device than its session (E-78 point 6 as sharpened on 2026-12-22, ADR-1774 gaps V1, V2 and V6, packages ML-18 to ML-20), so the workspace must not be local to the session's device.
  The bytes that today's mirror sends to the VM (only the files changed against the VM's manifest) and every call into the VM go between the two ends through a relay of the hub; a repository at a known commit may come from git instead, as a saving, never as a condition ([E-67](../KONZEPT.md#e-67): git holds the code).
  The ends are first the two runners (the session's runner exports and plans the mirror as today, the target's runner runs the calls in the VM), and later the two guests (ML-06), over the same relay.
  Pull request #1776 (ML-19) builds this stream for a test run: frames of at most 40 KiB on the device sockets with credit flow control; ML-18 adds the frames of a work VM's calls to it.
  The frames are encrypted end to end with a key pair the receiving end creates for this one relay and forgets with it; the hub sees ciphertext only and holds no key, as section 4 of ADR-1774 allows ("A transfer between devices may pass through the hub only without being stored there").
  The relay keeps nothing: no disk, no database row of the content, a bounded buffer in memory per relay; it carries the frames over the device WebSocket each end already holds (`GET /v1/device/ws`), each frame bounded and handled within 100 ms, so it adds no route of the kinds of ADR-1191 section 5.
  The hub records only the relay's ends, sizes, hashes and state, each statement within 100 ms ([E-87](../KONZEPT.md#e-87)), readable through the Agent API.
  The receiving end checks the hash of what it applied before a command runs; a reassignment repeats the transfer, never a command (ADR-1774 section 1 point 6, exactly once), and files the VM gives back take the same way in the other direction.
  The launcher carries none of it (D-2020-7, L8), and no VM and no device opens a listener: every end connects outward to the hub.
  Reason: this keeps every rule at once - no code at the hub (E-67, ADR-631 addendum of 2026-12-12), the decision of [E-92](../KONZEPT.md#e-92) that the transfer comes without a copy at the hub, the 100 ms bound and no new channel kind (E-87, ADR-1191), and no new process, account, sudo rule or lookup on macOS (E-96) - so it needs no further decision of the owner.
  A tunnel route of its own like the terminal's (`agent_hub.vnc.relay`) would be a new live channel and needs the owner's decision before it is built (ADR-1191 section 5); this design does not use one.
  Amended on 2026-12-31 by [ADR-4674](4674-data-between-two-devices-passes-a-process-of-its-own.md), after that decision of the owner: the frames pass the relay, a process of the hub of its own with a connection for each end, as soon as both devices know it; the device sockets carry them only for an older runner.
- **D-2020-14 The placement comes first, in today's runner.**
  After the owner's second decision of 2026-12-22, the placement packages ML-19 (#1776), ML-17 (#2046, which brings back the reverted #1845, with its open points), ML-18 and ML-20 come right after ML-01, with ML-21 and ML-22 of D-2020-15, before every other package.
  ML-18 to ML-20 therefore change today's runner: its calls into a VM go through the relay when the VM runs on another device, and it runs the calls of another device's session in a VM of its own.
  This counts as a fix of the open deviation of E-78 that the owner ordered first, which E-96 allows until the launcher's package (section 1 point 4): it adds no process, account, sudo rule, file, database or directory lookup on macOS, only frames over the WebSocket the runner already holds, and the relay's ends move unchanged into the guests with ML-06.
  Every text that binds a start to the device its session runs on is today's state, an open deviation, never a rule (section 10); no package introduces or keeps such a start.
  Reason: the owner's words „sowas wie "ich starte nur auf meinem bestehenden gerät" darf es nicht geben“ and the production figures of 2026-12-22 in the inventory.
- **D-2020-15 The free capacity of a device: the smallest free share of CPU, memory and disk.**
  - Resources: the CPU share free is `1 - cpu_use_pct / 100` and the memory share free `1 - memory_use_pct / 100`, the two figures the device already reports with every regular heartbeat (`agent_hub.scheduler.core.LOAD_KEYS`).
  - Disk: the room `disk_container_free_mib - disk_container_growth_mib - reserved`, as `agent_hub.scheduler.diskroom.session_room_mib` computes it with the hub's reservations of that device (`diskroom.reservations`), divided by the container's size `disk_container_size_mib`, a figure the device adds to its report (statfs of the container volume, measured, never judged).
  - Relative to the whole resource of the device for all three, as the CPU and memory figures already are; a disk share relative to the measured free space alone would call a nearly full container with nothing promised fully free.
  - Combination: the minimum of the three shares, each clamped to 0..1, so the binding resource decides and the API names it (`cpu`, `memory` or `disk`).
    The minimum is the existing rule of the score read the other way round (the score is the larger use, `core.score`, the owner's example in E-71: CPU at 100 % makes the device 100 % used), and it never calls a device free while one resource is gone.
    An average would call a device with no disk left and CPU and memory free 0.67 free; a product would understate a device whose resources are each half used (0.5 x 0.5 = 0.25, although every resource has half left).
  - Range and form: 0 to 1, stored as a whole number of thousandths (`free_milli`, 0 to 1000) with the binding resource and the three shares in thousandths.
  - Stored: at the receipt of every heartbeat that carries a load measurement, in the same transaction as the score, by `agent_hub.stream.presence.record_load`; the device measures and reports, the hub computes (E-76).
    The history `hub.device_load` gets the columns `free_milli`, `free_binding`, `free_cpu_milli`, `free_memory_milli` and `free_disk_milli`, and `hub.device` the copy of the newest one (`free_milli`, `free_binding`).
  - A device that reports no container size or no disk figures has no figure (null): the hub never falls back to another figure or a default, as for the score.
  - Served: in the `load` object of every device row of the Agent API, beside `score_pct` (`agent_hub.scheduler.load.load_json`): `free` (0 to 1, three decimals), `free_binding` and `free_shares` (`cpu`, `memory`, `disk`); the routes are the device lists of `agent_hub.platform.fleet` and `agent_hub.workgroups.read`.
    The request reads the stored columns only (`LOAD_COLUMNS`), never computes the figure (E-87, ADR-1191).
  - Placement (ML-22): the yes-or-no question "room for the VM" of E-71 also asks for the disk and memory of the work VM a new session lets expect (one work VM of 1 core, the size of a start that names none, E-84 point 2); among devices of equal occupancy (ADR-1452) the higher free figure comes first instead of the lower score.
    The occupancy stays first, because the owner's change of E-71 of 2026-12-16 put it there; the free figure takes the place of the score, which counts no disk.
  - Reason: the owner's words, and the production measurement of 2026-12-22 13:44 UTC in the inventory, where the disk bound all twelve devices while the score called the largest 81 % free.
- **D-2020-16 The launcher reaches its account by numeric IDs itself; launchd resolves no name.**
  The launcher's plist names no `UserName`, `GroupName` or `InitGroups`: with a `UserName`, launchd's `xpcproxy` resolves the name and calls `initgroups` before the program runs, which is a directory lookup and the step that ended the runner's LaunchDaemon with exit 78 in the stall.
  launchd therefore starts it as root, and its first act is `setgroups` with an empty list, `setgid` and then `setuid` to the fixed numeric IDs of its configuration, process-wide on macOS; only then does it lower its limits (D-2020-12), read its key and open its connection, and it never regains root.
  No name is resolved anywhere: not by launchd, not by the launcher, not at a restart by `KeepAlive` (L1, L6, L7); the rehearsal of L10 restarts the launcher while the directory service is stopped.
  Reason: a launcher that needs the directory service to start would fail exactly like the runner did, and its restart by the watchdog would be the restart that stalls.
- **D-2020-17 The watchdog keeps the evidence of a stall, without a login, a program or a lookup.**
  When the beat of L7 stops for its limit, before it ends the process, and when a `limactl` call runs into its deadline (L4), the watchdog writes one snapshot into its log (L9).
  The snapshot is the process table read with `sysctl` `KERN_PROC_ALL` (process ID, parent, numeric real and effective user ID, start time and command name of each process, and their counts per user and per parent) and the kernel's counts and limits of files and processes (`kern.num_files`, `kern.maxfiles`, `kern.maxproc`, `kern.maxprocperuid`).
  These are system calls that start no program and resolve no account (L1); numeric IDs stay numbers.
  A snapshot shows only the processes alive at its moment: long-lived processes and their spawners, not the short-lived ones of a storm, which the unified log or the gap of process IDs between two snapshots shows.
  At most one snapshot a minute and a fixed size each (the largest entries first, the rest counted), so a repeated stall cannot fill the log.
  The minute survives the restart of L7: at its start the launcher reads the time of the newest snapshot from its own log (L9), the only state L5 leaves it besides its key and configuration, and writes none while that time is less than a minute old.
  `spindump` and `log collect` need root, which the launcher gives up at its start (L1, L6), and section 1 excludes a further program with root.
  So they stay with the operator after the fact (the unified log of a stall can be collected after a reboot, as on 2026-12-22) and with O-2020-3; a spindump during a stall needs a person on the machine.
  Test: `launcher/internal/watchdog/evidence_test.go` (a stalled loop writes one snapshot of bounded size, a second stall within the minute writes none, also in a new process started after the first one ended, and the snapshot code starts no process and calls no directory function).
  Not in today's runner: it is an open deviation that section 1 point 4 forbids to extend, and `spindump` would need `sudo`, a directory lookup itself.
  Reason: on 2026-12-22 the data could not say whose processes were created at about 500 every 20 seconds (Context, "Open"); the process table with parent, numeric user and start time shows the living processes and their spawners at that moment, also when nobody can log in, and with the unified log it narrows down the short-lived ones.

### 9. Open decisions for the owner

- **O-2020-1 The operator's base operation on macOS.**
  A25 point 4 allows the operating system, remote access and the operator's monitoring on every device alike; on the device of the stall the operator's metrics exporter, the Cloudflare client of E-10 and the operator's scripts outside this repository run as well.
  Question: does „niemals mehr“ leave anything besides the launcher on macOS?
  Recommendation: the operating system, remote login and the egress client while O-2020-2 needs it; no exporter (the launcher's report carries capacity and health) and no operator script.
- **O-2020-2 The network boundary of the VMs without slot accounts.**
  Today pf tells VMs apart by their slot account, because Lima's user-mode network turns every connection of a guest into a socket of its host agent (ADR-059, 13-work-vm.md section 6), and a root watcher reloads the anchor every 2 seconds.
  With one account (L6) that boundary needs another mechanism.
  Options: (a) Lima's `vzNAT` network, where a guest's traffic is packets on the host's virtual bridge, filtered by interface with one anchor loaded at boot and no watcher; (b) the user-mode network with one account and today's rules, which loses the separation of the VMs on the host's loopback; (c) a gateway VM, which addendum 3 of ADR-059 excluded.
  Recommendation: (a), after a rehearsal on a test device that shows the separation of the VMs from each other, from the host and from the site network, and the egress only through the tunnel.
- **O-2020-3 Recovery without a login.**
  After the stall only a power cycle by hand helped.
  Options: (a) as today, by hand; (b) a power switch the hub controls, with nothing on macOS; (c) a reboot order of the launcher, outside the closed list of section 3 and with root.
  Recommendation: (b).
- **O-2020-4 Devices of an organization and the controller of dedicated Macs.**
  Question: do own devices of an organization (ADR-074, its maintenance daemon and the owner's account) and the controller of dedicated Macs get the same launcher and nothing else?
  Recommendation: yes; the functions D-538-1 leaves them move to the central executor, and dedicated Macs are steered from the hub (WP-05).
- **O-2020-5 Stopped VMs** (2026-12-26).
  Question: section 1 point 5 wants an ended VM gone, but today an idle work VM is stopped and keeps its disk for up to a day, and a stopped session VM keeps it without a limit; may a stopped VM stay on the device at all?
  Recommendation: an idle work VM is deleted instead of stopped; a session VM is deleted once a session is shown to resume on a new VM from its checkpoint without loss, and stays until then.
  Since #2959 the stopped work VM of a suspended session is deleted once nothing in it is unsaved; the question stays open for every other stopped VM.

### 10. What this decision corrects

- [KONZEPT](../KONZEPT.md): the rule [E-96](../KONZEPT.md#e-96), a line in E-62, E-76, E-78 and E-88 that names it, the row on E-78 and E-96 in part D, in the row on E-78 of part D the packages ML-17 to ML-20 for the placement on another device, in E-78 the owner's dated sharpening of point 6 of 2026-12-22, and in E-71 the owner's dated change of 2026-12-22 (the free capacity, D-2020-15).
- Every text that binds a start to the device its session runs on is now marked as today's state, an open deviation, never a rule (D-2020-14).
  These are [05-runner.md](../spec/05-runner.md) section 3.7, [13-work-vm.md](../spec/13-work-vm.md) (the note at its head and section 12.2a), [03-api.md](../spec/03-api.md) (`test.run`) and [16-ci-runners.md](../spec/16-ci-runners.md) (a note at its head for sections 6.6, 17.3, 18.1 and 18.6).
  They are also ADR-059 (decision 11, addendum 4 point 9), ADR-471, ADR-631, ADR-819, ADR-910, ADR-953, ADR-1284, ADR-1452 and ADR-1882 (its amendment of 2026-12-21: a reviewer never starts on its parent's device), each by a line of its status.
  The texts the revert #2036 restored, a subagent's preference for or fallback to its parent's device, are marked likewise (ML-17).
  They are [key-model.md](../key-model.md) (subagent), [03-api.md](../spec/03-api.md) (the closed parent device and the hub's terms of room), [05-runner.md](../spec/05-runner.md) section 13 and [device-certification.md](../runbooks/device-certification.md) ("What does not change").
  The code comments that say it are listed in the inventory for the package that changes their code.
- `CONTRIBUTING.md` and `REVIEW.md`: the rule as their own point; in the point on E-78 the local database is no longer on macOS.
- [ADR-059](059-work-vm-on-request.md): the slot accounts, the egress watcher and the slot homes on macOS are today's state that this decision removes (open decision O-2020-2 for the boundary).
- [ADR-538](538-a-runner-is-only-hardware.md) §6: after the strip a runner device keeps the launcher of section 3 and nothing else.
- [ADR-820](820-a-device-decides-nothing.md) §3: the physical necessities that stay on the device stay in the launcher or inside a VM, never in a further program on macOS.
- [ADR-1316](1316-hub-work-runs-only-on-the-hub.md): the execution that stays on a runner device runs inside its VMs, and on macOS only the launcher.
- [ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md): decision D-2020-7 closes the host path between the runner and a guest, and D-2020-13 is the workspace transfer its section 3 leaves to the implementation; its gaps V1 to V6 are the packages ML-17 to ML-20, which take up its open pull requests.
- [ADR-022](022-runner-local-stores.md): the runner's own PostgreSQL cluster on macOS is today's state that this decision removes (D-2020-3, D-2020-4).
- [ADR-074](074-own-device-without-terminal.md): on a runner device of the platform the maintenance daemon, the payload with its interpreter and the updates by the device itself are today's state that this decision removes; own devices of an organization wait for O-2020-4.
- [runner-logic-inventory.md](../runner-logic-inventory.md) and [runner-coordination-inventory.md](../runner-coordination-inventory.md): one line each says that what their packages leave on the device runs inside a VM and points to [runner-host-inventory.md](../runner-host-inventory.md).
- [01-requirements.md](../spec/01-requirements.md): the row E-96 of block R-E.
- [05-runner.md](../spec/05-runner.md) section 1 (one note at its head for the whole host daemon), section 1.4 and section 3.7: they describe today's state that this decision removes.
- [13-work-vm.md](../spec/13-work-vm.md) sections 6.1 to 6.4 and 6.6 (one note at the head of section 6): the slot accounts, the packet filter per account with its watcher, and the fail-closed check of that boundary through `sudo -n` with the tear-down of every work VM when it fails are today's state that this decision removes.
- The runbooks [runner-installation.md](../runbooks/runner-installation.md) and [work-vms.md](../runbooks/work-vms.md): they install today's state, which this decision removes; nothing in them is set up on a further device beyond what they already install.

## Amendment of 2026-12-23

A decision taken in the sense of the owner's decision, like those of section 8; the owner may reverse it.
It corrects the way D-2020-9 hands the boot data to the VM and this sentence of section 3 point 1: "The boot data reach the VM unchanged (cloud-init user data); the launcher neither reads nor keeps them (decision D-2020-9)."

- The boot data of a start reach the VM unchanged as the order's b64u text in the file `/var/lib/agent/boot.b64u` of the VM (owned by root, mode 0600), which Lima's provisioning writes.
- Reason: the pinned Lima writes the VM's cloud-init user data itself from its own template and takes no user data of the order's own, and its template is YAML, whose strings cannot carry arbitrary bytes unchanged.
- The launcher neither decodes, reads nor keeps them; the template that carries them to the one `limactl create` is removed after it, and Lima keeps its copy in the instance directory until the VM is deleted.
- A template that a launcher left because it ended during the `limactl create` is removed by the next launcher at its start, before its first round.
- The guest decodes them (package ML-06).
- The single-use enrollment code of D-2020-9, its validity of minutes and the VM's own key stay as they are.
- The descriptions of `start_params` and `$defs/boot` in `contracts/launcher/objects.json` follow in the same change as this amendment (package ML-04, `contracts/changes/ML-04.md`), text only.

It also adds one value to what a start order names in section 3 point 1, by the owner's decision of 2026-12-23 that the launcher refuses no order by a figure of its own (E-76):

- A start order names the room in GiB that must stay free on the VM volume after the launcher fetched its image, beyond the fetches in flight, for the disks of the VMs there (`reserve_gib` of `start_params`, a required field).
- The hub names it in every start order from its one value (`agent_hub.launcher.orders.RESERVE_GIB`, 8 GiB); a producer of orders never names it.
- The launcher applies it and has no value of its own: a fetch without that room fails `disk`, and a start order without the field or with one out of its bounds is refused `schema`.

## Amendment of 2026-12-25

The owner's decision, binding: „doch, die runnergeräte sollen sich selbst updaten, zwingend!“, together with „runnergeräte sind nur lim vm hoster, nichts anderes!“.
It is one narrow exception of section 1 points 1 and 4, of section 5 and of D-2020-6.

- A runner device of the platform fetches the approved, signed release by itself and installs it, without a person's command on the device ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 14).
- It downloads that release directly from GitHub and gets nothing else from there: the owner's exception of 2026-12-26 to rule [E-93](../KONZEPT.md#e-93), point 11.
- For that one more LaunchDaemon runs on macOS, `swiss.dfx.agent-runner.update`: once a minute, as root, it ends at once without an order.
- It checks the signature and the commit itself before it installs; without a valid approval nothing happens.
- The exception covers the update of the platform's own runner software and nothing else: no build, no test, no session and no other work on macOS, no further SSH key.
- A device an operator closed is left untouched, running VMs and their sessions go on, and an update that fails goes back to the previous release and stops the rollout with its reason.
- Section 5 describes the launcher after the work packages; when it replaces the runner, package ML-12 decides with this exception how the launcher's release reaches the device.
- The CI controller on one device is not covered: it stays an open deviation that ADR-538 P4 removes.

## Consequences

- A runner device becomes a launcher and its VMs; replacing it means installing one program on an empty Mac.
- The work packages ML-01 to ML-22 of [runner-host-inventory.md](../runner-host-inventory.md) move everything else, each as one pull request, in an order in which production keeps working after every package.
- Until the last package, today's runner still runs on macOS: an open deviation, fixed by pull request #2019 for its first cause and removed by the packages.
- The guard `tests/platform/test_runner_only_hosts_vms.py` lists the new row of part D and the rule texts; its list of LaunchDaemons shrinks to the launcher, and the update service of the amendment of 2026-12-25 while it is needed, with package ML-12.
